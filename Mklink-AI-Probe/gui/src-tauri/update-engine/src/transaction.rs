use super::{inventory::*, patch, scan};
use std::{
    collections::BTreeMap,
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
};

const TX: &str = ".mklink-transaction";
const HISTORY: &str = "_internal/gui/dist/assets/mime-v1";
const UNINSTALL: &str = "uninstall.exe";
type Journal = BTreeMap<String, (Option<String>, Option<String>)>;

fn dest(root: &Path, name: &str) -> io::Result<PathBuf> {
    if name == UNINSTALL {
        let p = root.join(name);
        check_node(&p)?;
        Ok(p)
    } else {
        checked(root, name)
    }
}

fn current(p: &Path) -> io::Result<Option<String>> {
    check_node(p)?;
    if p.try_exists()? {
        Ok(Some(hash(p)?))
    } else {
        Ok(None)
    }
}

fn save(path: &Path, data: &[u8]) -> io::Result<()> {
    fs::create_dir_all(path.parent().unwrap())?;
    let mut file = fs::File::create_new(path)?;
    file.write_all(data)?;
    file.sync_all()
}

// Only remove files we staged inside the reserved transaction directory.
// Never traverse a junction, a link or an unexpected directory.
fn cleanup(tx: &Path) -> io::Result<()> {
    fn discard(p: &Path) -> io::Result<()> {
        check_node(p)?;
        if p.is_dir() {
            for f in fs::read_dir(p)? {
                discard(&f?.path())?;
            }
            fs::remove_dir(p)
        } else {
            fs::remove_file(p)
        }
    }
    for name in [
        "next",
        "old",
        "journal.tmp",
        "committed.json",
        "writing.json",
    ] {
        let p = tx.join(name);
        check_node(&p)?;
        if p.try_exists()? {
            discard(&p)?;
        }
    }
    fs::remove_dir(tx)
}

fn rollback(root: &Path, tx: &Path, plan: &Journal) -> io::Result<()> {
    let backup = tx.join("old");
    check_node(&backup)?;
    for (name, (before, after)) in plan {
        let live = dest(root, name)?;
        let old = dest(&backup, name)?;
        let actual = current(&live)?;
        if &actual == before {
            continue;
        }
        if actual.is_some() && &actual != after {
            return Err(fail(format!("Modified during recovery: {name}")));
        }
        if before.is_some() && &current(&old)? != before {
            return Err(fail(format!("Missing backup: {name}")));
        }
        if actual.is_some() {
            fs::remove_file(&live)?;
        }
        if before.is_some() {
            fs::rename(old, &live)?;
        }
    }
    fs::remove_file(tx.join("pending.json"))?;
    cleanup(tx)
}

fn recover(root: &Path, tx: &Path) -> io::Result<()> {
    check_node(tx)?;
    if !tx.try_exists()? {
        return Ok(());
    }
    let pending = tx.join("pending.json");
    check_node(&pending)?;
    if pending.try_exists()? {
        let plan: Journal = serde_json::from_slice(&fs::read(&pending)?)?;
        rollback(root, tx, &plan)
    } else if ["writing.json", "committed.json"]
        .iter()
        .any(|n| tx.join(n).is_file())
    {
        cleanup(tx)
    } else if fs::read_dir(tx)?.next().is_none() {
        fs::remove_dir(tx)
    } else {
        Err(fail(
            "Unknown transaction state; keep directory for manual recovery",
        ))
    }
}

// Only obsolete, known filenames with their original digest are eligible.
// Pre-inventory versions can only retire web assets proven by the build catalog.
fn obsolete(root: &Path, old: &Files, target: &Files, history: &[u8]) -> io::Result<Files> {
    let mut candidates = old.clone();
    for line in std::str::from_utf8(history)
        .map_err(|_| fail("Bad asset list"))?
        .lines()
    {
        let (sha, file) = line
            .split_once(' ')
            .ok_or_else(|| fail("Bad asset entry"))?;
        if file.contains('/') || !(file.ends_with(".js") || file.ends_with(".css")) {
            return Err(fail("Bad historical filename"));
        }
        let name = format!("{HISTORY}/{file}");
        if !target.contains_key(&name) && current(&checked(root, &name)?)?.as_deref() == Some(sha) {
            candidates.insert(name, sha.to_owned());
        }
    }
    // Legacy dist-info shadows the new package version. NSIS already checked
    // these flat directories for writable, regular files before staging.
    let internal = root.join("_internal");
    check_node(&internal)?;
    if internal.is_dir() {
        for d in fs::read_dir(internal)? {
            let d = d?;
            let name = d.file_name().to_string_lossy().into_owned();
            if !(name == "mklink.egg-info"
                || (name
                    .strip_prefix("mklink-")
                    .is_some_and(|v| v.as_bytes().first().is_some_and(u8::is_ascii_digit))
                    && (name.ends_with(".dist-info") || name.ends_with(".egg-info"))))
            {
                continue;
            }
            check_node(&d.path())?;
            for p in fs::read_dir(d.path())? {
                let p = p?;
                let file = format!("_internal/{name}/{}", p.file_name().to_string_lossy());
                // Even in a legacy metadata folder, never infer ownership
                // of arbitrary files from the parent directory's name.
                if !target.contains_key(&file)
                    && matches!(
                        file.rsplit('/').next().unwrap(),
                        "METADATA"
                            | "WHEEL"
                            | "RECORD"
                            | "INSTALLER"
                            | "REQUESTED"
                            | "direct_url.json"
                            | "top_level.txt"
                            | "entry_points.txt"
                            | "dependency_links.txt"
                            | "requires.txt"
                            | "SOURCES.txt"
                            | "PKG-INFO"
                    )
                {
                    candidates.insert(file.clone(), hash(&checked(root, &file)?)?);
                }
            }
        }
    }
    let names: std::collections::HashSet<_> = target.keys().map(|n| n.to_lowercase()).collect();
    let mut remove = Files::new();
    for (name, sha) in candidates {
        if !names.contains(&name.to_lowercase())
            && current(&checked(root, &name)?)?.as_ref() == Some(&sha)
        {
            remove.insert(name, sha);
        }
    }
    Ok(remove)
}

fn stage(root: &Path, source: &Path, tx: &Path, delta: bool) -> io::Result<Journal> {
    let record = checked(root, RECORD)?;
    let (base, target, files) = if delta {
        let base = read(&source.join("base.json"))?;
        verify(root, &base)?;
        let target = read(&source.join("target.json"))?;
        (base, target, source.join("files"))
    } else {
        (
            read(&record).unwrap_or_default(),
            scan(source)?,
            source.to_owned(),
        )
    };
    let next = tx.join("next");
    let mut plan = Journal::new();
    let meta = source
        .parent()
        .ok_or_else(|| fail("Missing installer metadata"))?;
    let history = fs::read(meta.join("legacy-gui.sha256"))?;
    for (name, sha) in obsolete(root, &base, &target, &history)? {
        plan.insert(name, (Some(sha), None));
    }
    for (name, sha) in &target {
        if delta && base.get(name) == Some(sha) {
            continue;
        }
        let live = checked(root, name)?;
        let before = current(&live)?;
        if before.as_ref() == Some(sha) {
            continue;
        }
        let data = fs::read(checked(&files, name)?)?;
        let bytes = if delta && matches!(name.as_str(), MAIN | SERVICE) {
            patch::decode(&fs::read(&live)?, &data)?
        } else {
            data
        };
        if digest(&bytes) != *sha {
            return Err(fail(format!("Reconstruction failed: {name}")));
        }
        save(&checked(&next, name)?, &bytes)?;
        plan.insert(name.clone(), (before, Some(sha.clone())));
    }
    for (name, data) in [
        (RECORD, serde_json::to_vec(&target)?),
        (UNINSTALL, fs::read(meta.join("new-uninstall.exe"))?),
    ] {
        let live = dest(root, name)?;
        let before = current(&live)?;
        let sha = digest(&data);
        if before.as_ref() != Some(&sha) {
            save(&dest(&next, name)?, &data)?;
            plan.insert(name.into(), (before, Some(sha)));
        }
    }
    Ok(plan)
}

fn replace(root: &Path, tx: &Path, plan: &Journal) -> io::Result<()> {
    let backup = tx.join("old");
    let next = tx.join("next");
    check_node(&backup)?;
    check_node(&next)?;
    // Keep the launcher out of use until all its dependencies have landed.
    for (name, (before, _)) in plan
        .iter()
        .filter(|(n, _)| n.as_str() == MAIN)
        .chain(plan.iter().filter(|(n, _)| n.as_str() != MAIN))
    {
        let live = dest(root, name)?;
        if &current(&live)? != before {
            return Err(fail(format!("Changed before switch: {name}")));
        }
        if before.is_some() {
            let path = dest(&backup, name)?;
            fs::create_dir_all(path.parent().unwrap())?;
            fs::rename(live, path)?;
        }
    }
    for (name, (_, after)) in plan
        .iter()
        .filter(|(n, _)| n.as_str() != MAIN)
        .chain(plan.iter().filter(|(n, _)| n.as_str() == MAIN))
    {
        if after.is_some() {
            let live = dest(root, name)?;
            fs::create_dir_all(live.parent().unwrap())?;
            fs::rename(dest(&next, name)?, &live)?;
            if &current(&live)? != after {
                return Err(fail(format!("Bad installed file: {name}")));
            }
        }
    }
    let target = read(&checked(root, RECORD)?)?;
    verify(root, &target)
}

pub fn apply(
    root: &Path,
    source: &Path,
    delta: bool,
    health: impl FnOnce(&Path) -> io::Result<()>,
) -> io::Result<()> {
    check_root(root)?;
    check_root(source)?;
    let tx = root.join(TX);
    recover(root, &tx)?;
    fs::create_dir(&tx)?;
    let marker = tx.join("writing.json");
    save(&marker, b"staging")?;
    let plan = match stage(root, source, &tx, delta) {
        Ok(plan) => plan,
        Err(e) => {
            cleanup(&tx)?;
            return Err(e);
        }
    };
    let pending = tx.join("pending.json");
    let journal = tx.join("journal.tmp");
    if let Err(e) =
        save(&journal, &serde_json::to_vec(&plan)?).and_then(|_| fs::rename(&journal, &pending))
    {
        cleanup(&tx)?;
        return Err(e);
    }
    let result = replace(root, &tx, &plan)
        .and_then(|_| health(root))
        .and_then(|_| fs::rename(&pending, tx.join("committed.json")));
    if let Err(e) = result {
        rollback(root, &tx, &plan).map_err(|r| fail(format!("{e}; recovery retained: {r}")))?;
        return Err(fail(format!("Rolled back: {e}")));
    }
    for (name, (_, after)) in &plan {
        if after.is_none() {
            let _ = fs::remove_dir(root.join(name).parent().unwrap());
        }
    }
    if let Err(e) = cleanup(&tx) {
        eprintln!("Committed, pending cleanup: {e}");
    }
    Ok(())
}

#[cfg(test)]
mod tests;
