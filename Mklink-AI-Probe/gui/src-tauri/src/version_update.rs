/// Only hash the installed tree when the user chooses to download a release
/// offering a delta. Missing, interrupted or modified installs use full setup.
#[tauri::command]
pub(crate) async fn desktop_update_base() -> Option<String> {
    #[cfg(target_os = "windows")]
    {
        use crate::update_inventory::*;
        tauri::async_runtime::spawn_blocking(|| {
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
    None
}

// A repackaged release can carry different SemVer build metadata at the same version.
pub fn updater() -> tauri_plugin_updater::Builder {
    tauri_plugin_updater::Builder::new()
        .default_version_comparator(|installed, release| {
            release.version.cmp_precedence(&installed).is_gt()
        })
}
