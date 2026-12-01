use crate::{request_desktop_exit, Sidecar};
use serde::Deserialize;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use tauri::{Emitter, Manager, State, Window};

#[derive(Default)]
pub(crate) struct ClosePrompt(AtomicBool);

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub(crate) enum CloseAction {
    Hide,
    Exit,
    Cancel,
}

fn preference_path(window: &Window) -> tauri::Result<PathBuf> {
    #[cfg(windows)]
    if let Some(root) = std::env::var_os("APPDATA")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
    {
        return Ok(root.join(&window.config().identifier).join("close-action"));
    }
    Ok(window.path().app_config_dir()?.join("close-action"))
}

fn read_choice(path: &Path) -> Option<CloseAction> {
    match std::fs::read_to_string(path).ok()?.as_str() {
        "exit" => Some(CloseAction::Exit),
        "hide" => Some(CloseAction::Hide),
        _ => None,
    }
}

fn save_choice(path: &Path, action: CloseAction) -> io::Result<()> {
    let text = match action {
        CloseAction::Hide => "hide",
        CloseAction::Exit => "exit",
        CloseAction::Cancel => return Ok(()),
    };
    let directory = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
    std::fs::create_dir_all(directory)?;
    let mut temp = tempfile::NamedTempFile::new_in(directory)?;
    temp.write_all(text.as_bytes())?;
    temp.as_file().sync_all()?;
    temp.persist(path)?;
    Ok(())
}

fn apply(window: &Window, action: CloseAction) -> Result<(), String> {
    match action {
        CloseAction::Exit => request_desktop_exit(
            window.app_handle().clone(),
            window.state::<Sidecar>().shutdown.clone(),
        ),
        CloseAction::Hide => {
            window.hide().map_err(|e| e.to_string())?;
            #[cfg(target_os = "macos")]
            if let Err(error) = window
                .app_handle()
                .set_activation_policy(tauri::ActivationPolicy::Accessory)
            {
                eprintln!("[tauri] could not hide the Dock icon: {error}");
            }
        }
        CloseAction::Cancel => {}
    }
    Ok(())
}

pub(crate) fn request(window: &Window) {
    if let Some(action) = preference_path(window).ok().and_then(|p| read_choice(&p)) {
        if apply(window, action).is_ok() {
            return;
        }
    }
    // A click during the splash must survive until the WebView has subscribed.
    window
        .state::<ClosePrompt>()
        .0
        .store(true, Ordering::Release);
    if let Err(error) = window.emit("desktop-close-requested", ()) {
        eprintln!("[tauri] could not present close choices: {error}");
    }
}

#[tauri::command]
pub(crate) fn desktop_close_pending(prompt: State<'_, ClosePrompt>) -> bool {
    prompt.0.load(Ordering::Acquire)
}

#[tauri::command]
pub(crate) fn resolve_desktop_close(
    window: Window,
    prompt: State<'_, ClosePrompt>,
    action: CloseAction,
    remember: bool,
) -> Result<(), String> {
    if window.label() != "main" || !prompt.0.swap(false, Ordering::AcqRel) {
        return Ok(());
    }
    let result = (|| {
        if remember && action != CloseAction::Cancel {
            let path = preference_path(&window).map_err(|e| e.to_string())?;
            save_choice(&path, action).map_err(|e| format!("Cannot save close preference: {e}"))?;
        }
        apply(&window, action)
    })();
    if result.is_err() {
        prompt.0.store(true, Ordering::Release);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn loads_only_an_explicit_remembered_action() {
        let home = tempfile::tempdir().unwrap();
        let file = home.path().join("app/close-action");
        assert_eq!(read_choice(&file), None);
        save_choice(&file, CloseAction::Cancel).unwrap();
        assert!(!file.exists());
        save_choice(&file, CloseAction::Hide).unwrap();
        assert_eq!(read_choice(&file), Some(CloseAction::Hide));
        save_choice(&file, CloseAction::Exit).unwrap();
        assert_eq!(read_choice(&file), Some(CloseAction::Exit));
        std::fs::write(&file, "invalid").unwrap();
        assert_eq!(read_choice(&file), None);
    }
}
