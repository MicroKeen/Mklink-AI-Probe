/// Only hash the installed tree when the user chooses to download a release
/// offering a delta. Missing, interrupted or modified installs use full setup.
#[tauri::command]
pub(crate) async fn desktop_update_base(app: tauri::AppHandle) -> Option<String> {
    #[cfg(target_os = "windows")]
    {
        use tauri::Manager;
        use crate::update_inventory::*;
        let fallback = app.path().home_dir().ok()?.join(".mklink/full-update-required");
        tauri::async_runtime::spawn_blocking(move || {
            if fallback.try_exists().ok()? {
                return None;
            }
            let exe = std::env::current_exe().ok()?;
            let root = exe.parent()?;
            check_root(root).ok()?;
            if root.join(".mklink-transaction").try_exists().ok()? {
                return None;
            }
            let files = read(&root.join(RECORD)).ok()?;
            verify(root, &files).ok()?;
            Some(identity(&files))
        }).await.ok().flatten()
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = app;
        None
    }
}

// A repackaged release can carry different SemVer build metadata at the same version.
pub fn updater() -> tauri_plugin_updater::Builder {
    tauri_plugin_updater::Builder::new()
        .default_version_comparator(|installed, release| {
            release.version.cmp_precedence(&installed).is_gt()
        })
}
