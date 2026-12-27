//! Offline helper embedded in the signed NSIS installer. No networking,
//! subprocess selection from the patch, or access to application settings.
mod inventory;
mod patch;
mod transaction;

use inventory::*;
use std::{
    env, fs, io,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};

fn scan(root: &Path) -> io::Result<Files> {
    fn walk(dir: &Path, prefix: &str, files: &mut Files) -> io::Result<()> {
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let p = entry.path();
            check_node(&p)?;
            let name = format!(
                "{prefix}{}",
                entry
                    .file_name()
                    .into_string()
                    .map_err(|_| fail("Non-Unicode path"))?
            );
            if entry.file_type()?.is_dir() {
                walk(&p, &format!("{name}/"), files)?;
            } else if entry.file_type()?.is_file() {
                files.insert(name, hash(&p)?);
            } else {
                return Err(fail("Unexpected file type"));
            }
        }
        Ok(())
    }
    check_root(root)?;
    let mut files = Files::new();
    walk(root, "", &mut files)?;
    validate(&files)?;
    Ok(files)
}

fn make(old: &Path, new: &Path, out: &Path) -> io::Result<()> {
    let base = scan(old)?;
    let target = scan(new)?;
    fs::create_dir(out)?;
    fs::write(out.join("base.json"), serde_json::to_vec(&base)?)?;
    fs::write(out.join("target.json"), serde_json::to_vec(&target)?)?;
    for (name, sha) in &target {
        if base.get(name) == Some(sha) {
            continue;
        }
        let path = out.join("files").join(name);
        fs::create_dir_all(path.parent().unwrap())?;
        if matches!(name.as_str(), MAIN | SERVICE) {
            let before = fs::read(old.join(name))?;
            let after = fs::read(new.join(name))?;
            let bytes = patch::encode(&before, &after)?;
            if patch::decode(&before, &bytes)? != after {
                return Err(fail("Delta did not round-trip"));
            }
            fs::write(path, bytes)?;
        } else {
            fs::copy(new.join(name), path)?;
        }
    }
    println!("{}", identity(&base));
    Ok(())
}

// Both entry points exit before creating a window, touching hardware or starting a server.
fn probe(root: &Path) -> io::Result<()> {
    for name in [MAIN, SERVICE] {
        let mut cmd = Command::new(root.join(name));
        cmd.current_dir(root)
            .arg("--internal-update-check")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        let mut child = cmd.spawn()?;
        let start = Instant::now();
        loop {
            if let Some(status) = child.try_wait()? {
                if !status.success() {
                    return Err(fail(format!("{name} startup check failed: {status}")));
                }
                break;
            }
            if start.elapsed() > Duration::from_secs(30) {
                child.kill()?;
                child.wait()?;
                return Err(fail(format!("{name} startup check timed out")));
            }
            std::thread::sleep(Duration::from_millis(40));
        }
    }
    Ok(())
}

fn run() -> io::Result<()> {
    let args: Vec<PathBuf> = env::args_os().skip(1).map(PathBuf::from).collect();
    match &args[..] {
        [cmd, old, new, out] if cmd == Path::new("make") => make(old, new, out),
        [cmd, root, source] if cmd == Path::new("full") || cmd == Path::new("delta") => {
            transaction::apply(root, source, cmd == Path::new("delta"), probe)
        }
        _ => Err(fail("Invalid update arguments")),
    }
}

fn main() {
    if let Err(err) = run() {
        eprintln!("MKLink update: {err}");
        std::process::exit(1);
    }
}
