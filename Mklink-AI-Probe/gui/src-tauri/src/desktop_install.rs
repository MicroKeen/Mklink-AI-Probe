use crate::Sidecar;
use std::fs::{File, OpenOptions, TryLockError};
use std::io;
use std::path::Path;
use std::sync::Mutex;
use tauri::{Manager, State};

#[derive(Default)]
pub struct DesktopInstall(Mutex<Option<File>>);

impl DesktopInstall {
    #[cfg(unix)]
    pub fn is_active(&self) -> bool {
        self.0.lock().unwrap().is_some()
    }

    fn begin(&self, home: &Path) -> io::Result<bool> {
        let mut held = self.0.lock().unwrap();
        if held.is_some() {
            return Ok(false);
        }
        // Shared with firmware writes from the GUI, CLI and MCP, across probes
        // and workspaces. An idle window or a capture holds no lock.
        let dir = home.join(".mklink");
        std::fs::create_dir_all(&dir)?;
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(dir.join("desktop-install.lock"))?;
        match file.try_lock() {
            Ok(()) => {
                *held = Some(file);
                Ok(true)
            }
            Err(TryLockError::WouldBlock) => Ok(false),
            Err(TryLockError::Error(error)) => Err(error),
        }
    }
}

#[tauri::command]
pub(crate) fn begin_desktop_install(
    app: tauri::AppHandle,
    state: State<'_, Sidecar>,
) -> Result<bool, String> {
    let home = app.path().home_dir().map_err(|e| e.to_string())?;
    state.install.begin(&home).map_err(|e| {
        format!(
            "{}: {e}",
            home.join(".mklink/desktop-install.lock").display()
        )
    })
}

#[tauri::command]
pub(crate) fn end_desktop_install(state: State<'_, Sidecar>) {
    state.install.0.lock().unwrap().take();
}

// Windows NSIS runs its own process cleanup after the updater hands it the signed package.
// Unix replaces the files in-process, so stop the old processes before that handoff.
#[tauri::command]
pub(crate) async fn prepare_desktop_overwrite(app: tauri::AppHandle) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state: State<Sidecar> = app.state();
        let _lifecycle = state.lifecycle.lock().map_err(|e| e.to_string())?;
        let held = state.install.0.lock().map_err(|e| e.to_string())?;
        if held.is_none() {
            return Err("Desktop installation lock is required".into());
        }
        #[cfg(unix)]
        {
            use crate::{resolve_sidecar_launch, SidecarLaunch};
            use std::process::Command;
            let mut command = match resolve_sidecar_launch()? {
                SidecarLaunch::Bundled(path) => Command::new(path),
                SidecarLaunch::Python(python) => {
                    let mut command = Command::new(python);
                    command.args(["-m", "mklink"]);
                    command
                }
            };
            let result = command
                .arg("--internal-desktop-overwrite")
                .arg(std::process::id().to_string())
                .output()
                .map_err(|e| format!("Cannot prepare desktop overwrite: {e}"))?;
            if !result.status.success() {
                return Err(format!("Cannot stop MKLink backends: {}", String::from_utf8_lossy(&result.stderr).trim()));
            }
        }
        Ok(())
    }).await.map_err(|e| e.to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn firmware_and_installers_coordinate_across_handles() {
        let home = std::env::temp_dir().join(format!("mklink-update-{}", rand::random::<u64>()));
        let first = DesktopInstall::default();
        let second = DesktopInstall::default();
        assert!(first.begin(&home).unwrap());
        assert!(!first.begin(&home).unwrap());
        assert!(!second.begin(&home).unwrap());
        let path = home.join(".mklink/desktop-install.lock");
        let reader = File::open(&path).unwrap();
        assert!(matches!(
            reader.try_lock_shared(),
            Err(TryLockError::WouldBlock)
        ));
        first.0.lock().unwrap().take();
        reader.try_lock_shared().unwrap();
        assert!(!second.begin(&home).unwrap());
        drop(reader);
        assert!(second.begin(&home).unwrap());
        drop(second);
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(home.join(".mklink")).unwrap();
        std::fs::remove_dir(home).unwrap();
    }
}
