//! Shared by the installed launcher (selection) and the signed installer (enforcement).
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashSet},
    fs, io,
    path::{Path, PathBuf},
};

pub type Files = BTreeMap<String, String>;
pub const RECORD: &str = ".mklink-installed.json";
pub const MAIN: &str = "mklink-ai-probe.exe";
pub const SERVICE: &str = "mklink-sidecar.exe";

pub fn fail(msg: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, msg.into())
}

pub fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

pub fn hash(path: &Path) -> io::Result<String> {
    let mut state = Sha256::new();
    io::copy(&mut fs::File::open(path)?, &mut state)?;
    Ok(format!("{:x}", state.finalize()))
}

pub fn check_node(path: &Path) -> io::Result<()> {
    match fs::symlink_metadata(path) {
        Ok(meta) => {
            #[cfg(windows)]
            let link = std::os::windows::fs::MetadataExt::file_attributes(&meta) & 0x400 != 0;
            #[cfg(not(windows))]
            let link = meta.is_symlink();
            if link {
                return Err(fail(format!("Unexpected link: {}", path.display())));
            }
            Ok(())
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e),
    }
}

pub fn check_root(root: &Path) -> io::Result<()> {
    if !root.is_absolute() || !root.is_dir() || root.parent().is_none() {
        return Err(fail("Expected an absolute application directory"));
    }
    for dir in root.ancestors() {
        check_node(dir)?;
    }
    Ok(())
}

fn valid(name: &str) -> bool {
    if !matches!(
        name,
        MAIN | SERVICE | "mklink-stcp.dll" | "resources/THIRD-PARTY-NOTICES.txt"
    ) && !name.starts_with("_internal/")
    {
        return false;
    }
    name.split('/').all(|s| {
        let stem = s.split('.').next().unwrap_or("").to_ascii_uppercase();
        !s.is_empty()
            && !s.ends_with([' ', '.'])
            && !s.contains(['\\', ':', '*', '?', '"', '<', '>', '|', '~'])
            && !s.chars().any(char::is_control)
            && !matches!(
                stem.as_str(),
                "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
            )
            && !(stem.len() == 4
                && (stem.starts_with("COM") || stem.starts_with("LPT"))
                && stem.as_bytes()[3].is_ascii_digit())
    })
}

pub fn checked(root: &Path, name: &str) -> io::Result<PathBuf> {
    if name != RECORD && !valid(name) {
        return Err(fail(format!("Invalid payload path: {name}")));
    }
    let mut path = root.to_owned();
    for part in name.split('/') {
        path.push(part);
        check_node(&path)?;
    }
    Ok(path)
}

pub fn validate(files: &Files) -> io::Result<()> {
    let mut seen = HashSet::new();
    for (name, sha) in files {
        if !valid(name)
            || !seen.insert(name.to_lowercase())
            || sha.len() != 64
            || !sha.bytes().all(|c| c.is_ascii_hexdigit())
        {
            return Err(fail(format!("Invalid entry: {name}")));
        }
    }
    for required in [
        MAIN,
        SERVICE,
        "mklink-stcp.dll",
        "_internal/gui/dist/index.html",
        "_internal/mklink/builtin_flm/manifest.json",
        "_internal/mklink/builtin_packs/manifest.json",
    ] {
        if !files.contains_key(required) {
            return Err(fail(format!("Missing required file: {required}")));
        }
    }
    Ok(())
}

pub fn read(path: &Path) -> io::Result<Files> {
    check_node(path)?;
    if path.metadata()?.len() > 16 * 1024 * 1024 {
        return Err(fail("Oversized inventory"));
    }
    let files = serde_json::from_slice(&fs::read(path)?)?;
    validate(&files)?;
    Ok(files)
}

pub fn verify(root: &Path, files: &Files) -> io::Result<()> {
    check_root(root)?;
    for (name, sha) in files {
        if hash(&checked(root, name)?)? != *sha {
            return Err(fail(format!("File mismatch: {name}")));
        }
    }
    Ok(())
}

pub fn identity(files: &Files) -> String {
    digest(&serde_json::to_vec(files).unwrap())
}
