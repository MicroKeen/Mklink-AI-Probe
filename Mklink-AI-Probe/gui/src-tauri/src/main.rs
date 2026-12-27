#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    #[cfg(target_os = "windows")]
    {
        let arguments = std::env::args().collect::<Vec<_>>();
        if arguments.len() == 2 && arguments[1] == "--internal-update-check" {
            // Exercise the installed executable and its loader without a WebView
            // or acquiring any shared backend/device leases.
            let ok = std::env::current_exe().ok().and_then(|exe| {
                Some(exe.parent()?.join("_internal/gui/dist/index.html").is_file())
            }).unwrap_or(false);
            std::process::exit(if ok { 0 } else { 1 });
        }
        if arguments.len() == 3 && arguments[1] == "--manage-usb-port-names" {
            let code = match mklink_ai_probe_lib::run_usb_port_naming_cli(&arguments[2]) {
                Ok(_) => 0,
                Err(error) => {
                    eprintln!("MKLink USB port naming failed: {error}");
                    1
                }
            };
            std::process::exit(code);
        }
    }
    mklink_ai_probe_lib::run()
}
