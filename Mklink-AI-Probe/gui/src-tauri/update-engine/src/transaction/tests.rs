use super::*;
use std::sync::atomic::{AtomicU32, Ordering};

struct Lab(PathBuf);
impl Drop for Lab {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

fn fixture() -> (Lab, PathBuf, PathBuf) {
    static ID: AtomicU32 = AtomicU32::new(0);
    let base = std::env::temp_dir().join(format!(
        "mklink-test-{}-{}",
        std::process::id(),
        ID.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&base).unwrap();
    let app = base.join("app");
    let source = base.join("payload");
    fs::create_dir(&app).unwrap();
    save(&base.join("new-uninstall.exe"), b"uninstaller").unwrap();
    save(&base.join("legacy-gui.sha256"), b"").unwrap();
    for path in [
        MAIN,
        SERVICE,
        "mklink-stcp.dll",
        "_internal/gui/dist/index.html",
        "_internal/mklink/builtin_flm/manifest.json",
        "_internal/mklink/builtin_packs/manifest.json",
        "_internal/retire.js",
        "_internal/edited.css",
    ] {
        save(&source.join(path), path.as_bytes()).unwrap();
    }
    apply(&app, &source, false, |_| Ok(())).unwrap();
    save(&app.join("private.flm"), b"mine").unwrap();
    (Lab(base), app, source)
}

#[test]
fn staged_files_revert_after_unhealthy_launch() {
    let (_lab, root, source) = fixture();
    let old = fs::read(root.join(RECORD)).unwrap();
    fs::write(source.join(MAIN), b"next").unwrap();
    fs::remove_file(source.join("_internal/retire.js")).unwrap();
    save(&source.join("_internal/new.js"), b"extra").unwrap();
    let result = apply(&root, &source, false, |path| {
        assert_eq!(fs::read(path.join(MAIN))?, b"next");
        assert!(!path.join("_internal/retire.js").exists());
        Err(fail("unhealthy"))
    });
    assert!(result.unwrap_err().to_string().contains("Rolled back"));
    assert!(!root.join(TX).exists());
    assert_eq!(old, fs::read(root.join(RECORD)).unwrap());
    verify(&root, &read(&root.join(RECORD)).unwrap()).unwrap();
    assert!(!root.join("_internal/new.js").exists());
    assert_eq!(fs::read(root.join("private.flm")).unwrap(), b"mine");
}

#[test]
fn restart_recovers_after_interrupted_rename_and_preserves_edits() {
    let (_lab, root, source) = fixture();
    let tx = root.join(TX);
    let old = tx.join("old");
    fs::create_dir_all(&old).unwrap();
    let journal = Journal::from([(
        MAIN.into(),
        (Some(hash(&root.join(MAIN)).unwrap()), Some(digest(b"next"))),
    )]);
    save(
        &tx.join("pending.json"),
        &serde_json::to_vec(&journal).unwrap(),
    )
    .unwrap();
    fs::rename(root.join(MAIN), old.join(MAIN)).unwrap();
    recover(&root, &tx).unwrap();
    verify(&root, &read(&root.join(RECORD)).unwrap()).unwrap();
    fs::write(root.join("_internal/edited.css"), b"custom").unwrap();
    fs::remove_file(source.join("_internal/edited.css")).unwrap();
    fs::remove_file(source.join("_internal/retire.js")).unwrap();
    save(
        &root.join("_internal/mklink-0.5.7.dist-info/customer.txt"),
        b"user",
    )
    .unwrap();
    apply(&root, &source, false, |_| Ok(())).unwrap();
    assert!(!root.join("_internal/retire.js").exists());
    assert_eq!(
        fs::read(root.join("_internal/edited.css")).unwrap(),
        b"custom"
    );
    assert!(root
        .join("_internal/mklink-0.5.7.dist-info/customer.txt")
        .exists());
}

#[test]
fn unsafe_or_ambiguous_inventory_is_rejected() {
    let (_lab, root, source) = fixture();
    for name in [
        "_internal//foo",
        "_internal/../user",
        "_internal/CON.txt",
        "_internal/a:b",
        "_internal/C:/file",
        "d:/file",
        "private.flm",
        "_internal/COM1",
        "_internal/a. ",
        "_internal\\escape",
        "uninstall.exe",
    ] {
        assert!(checked(&root, name).is_err(), "{name}");
    }
    let mut files = scan(&source).unwrap();
    files.insert(MAIN.to_uppercase(), digest(b"other"));
    assert!(validate(&files).is_err());
    files.remove(&MAIN.to_uppercase());
    files.remove(SERVICE);
    assert!(validate(&files).is_err());
}

#[test]
fn corruption_and_missing_base_are_detected_before_switch() {
    let (_lab, app, source) = fixture();
    let delta = source.with_file_name("delta");
    fs::write(source.join(MAIN), b"test").unwrap();
    let old = read(&app.join(RECORD)).unwrap();
    save(&delta.join("base.json"), &serde_json::to_vec(&old).unwrap()).unwrap();
    save(
        &delta.join("target.json"),
        &serde_json::to_vec(&scan(&source).unwrap()).unwrap(),
    )
    .unwrap();
    save(&delta.join("files").join(MAIN), b"bad").unwrap();
    assert!(apply(&app, &delta, true, |_| panic!("not reachable")).is_err());
    verify(&app, &old).unwrap();
    fs::write(app.join(SERVICE), b"local").unwrap();
    assert!(apply(&app, &delta, true, |_| panic!("not reachable")).is_err());
    assert_eq!(fs::read(app.join(SERVICE)).unwrap(), b"local");
    assert!(!app.join(TX).exists());
}
