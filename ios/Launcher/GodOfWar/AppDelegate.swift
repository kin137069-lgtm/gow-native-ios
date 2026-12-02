import UIKit

// God of War (PS2) iOS launcher: a single menu screen. The app itself never
// draws the game; Play hands the disc's ELF to the C++ runtime
// (ps2_ios_run, in the ps2EntryRunner static library), which takes over the
// screen on the main thread. Quitting the game ends the process, so there is
// no return to this menu.

@main
final class AppDelegate: UIResponder, UIApplicationDelegate {

    var window: UIWindow?

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
    ) -> Bool {
        let window = UIWindow(frame: UIScreen.main.bounds)
        window.rootViewController = ViewController()
        window.makeKeyAndVisible()
        self.window = window
        return true
    }

    // The game is landscape-only (see Info.plist); keep it that way even if
    // the phone is turned while the menu is up.
    func application(
        _ application: UIApplication,
        supportedInterfaceOrientationsFor window: UIWindow?
    ) -> UIInterfaceOrientationMask {
        return .landscape
    }
}
