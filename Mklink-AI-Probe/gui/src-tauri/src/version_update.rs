// A repackaged release can carry different SemVer build metadata at the same version.
pub fn updater() -> tauri_plugin_updater::Builder {
    tauri_plugin_updater::Builder::new()
        .default_version_comparator(|installed, release| {
            release.version.cmp_precedence(&installed).is_gt()
        })
}
