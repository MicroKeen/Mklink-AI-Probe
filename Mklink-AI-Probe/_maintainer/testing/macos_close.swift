// Press the native red close button of exactly the application PID under test.
import AppKit
import ApplicationServices

guard AXIsProcessTrusted() else {
    print("macOS red-button check skipped: Accessibility permission unavailable")
    exit(77)
}
guard CommandLine.arguments.count == 2, let pid = Int32(CommandLine.arguments[1]) else {
    exit(2)
}
func attribute(_ item: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(item, key as CFString, &value) == .success ? value : nil
}

let app = AXUIElementCreateApplication(pid)
let deadline = Date().addingTimeInterval(20)
repeat {
    if let windows = attribute(app, kAXWindowsAttribute) as? [AXUIElement],
       let main = windows.first(where: { attribute($0, kAXTitleAttribute) as? String == "Mklink AI Probe" }),
       let button = attribute(main, kAXCloseButtonAttribute),
       CFGetTypeID(button) == AXUIElementGetTypeID() {
        let result = AXUIElementPerformAction(button as! AXUIElement, kAXPressAction as CFString)
        // The owner may exit before the AX reply arrives. The caller checks actual process exit.
        exit(result == .success || result == .cannotComplete ? 0 : 1)
    }
    RunLoop.current.run(until: Date().addingTimeInterval(0.1))
} while Date() < deadline
FileHandle.standardError.write(Data("No close button on the MKLink main window for PID \(pid)\n".utf8))
exit(1)
