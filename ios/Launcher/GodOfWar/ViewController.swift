import UIKit

// The launcher's one screen: title, disc status, two settings, Play.
// No save management, no file importer, no network.
final class ViewController: UIViewController {

    // MARK: - Disc location

    // The prepared disc folder, as the pipeline produces it: the folder is
    // the CD root and keeps the original ELF name (see the fork's AGENTS.md:
    // the runtime registers overrides for the ELF file name and uses its
    // folder as the CD root).
    private static let discFolderName = "disc-usa"
    private static let elfFileName = "SCUS_973.99"

    // MARK: - Settings (UserDefaults keys)

    private static let hwScaleDefaultsKey = "gow.hwScale"         // Int, 1 or 2
    private static let dmc5DefaultsKey = "gow.dmc5Controls"       // Bool

    private var elfURL: URL? {
        guard let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first
        else { return nil }
        return documents
            .appendingPathComponent(Self.discFolderName)
            .appendingPathComponent(Self.elfFileName)
    }

    private var discReady: Bool {
        guard let path = elfURL?.path else { return false }
        return FileManager.default.isReadableFile(atPath: path)
    }

    private var hwScale: Int {
        get {
            let saved = UserDefaults.standard.integer(forKey: Self.hwScaleDefaultsKey)
            return saved == 2 ? 2 : 1
        }
        set { UserDefaults.standard.set(newValue, forKey: Self.hwScaleDefaultsKey) }
    }

    private var dmc5Controls: Bool {
        get { UserDefaults.standard.bool(forKey: Self.dmc5DefaultsKey) }
        set { UserDefaults.standard.set(newValue, forKey: Self.dmc5DefaultsKey) }
    }

    // MARK: - UI

    private let titleLabel = UILabel()
    private let subtitleLabel = UILabel()
    private let statusLabel = UILabel()
    private let instructionsLabel = UILabel()
    private let scaleControl = UISegmentedControl(items: ["1x", "2x"])
    private let dmc5Switch = UISwitch()
    private let playButton = UIButton(type: .system)
    private let footnoteLabel = UILabel()

    private var launching = false

    override func viewDidLoad() {
        super.viewDidLoad()
        // Defaults: internal scale 1x (the 2.5 GB memory cap on a 4 GB
        // phone), DMC-style controls on (as in the desktop port).
        UserDefaults.standard.register(defaults: [
            Self.hwScaleDefaultsKey: 1,
            Self.dmc5DefaultsKey: true,
        ])
        view.backgroundColor = UIColor(red: 0.07, green: 0.02, blue: 0.02, alpha: 1.0)
        buildLayout()
        scaleControl.selectedSegmentIndex = hwScale == 2 ? 1 : 0
        dmc5Switch.isOn = dmc5Controls
        refreshDiscStatus()
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(refreshDiscStatus),
            name: UIApplication.willEnterForegroundNotification,
            object: nil
        )
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        // The disc folder may have been copied in while the app was in the
        // background; re-check every time the menu appears.
        refreshDiscStatus()
    }

    override var supportedInterfaceOrientations: UIInterfaceOrientationMask { .landscape }
    override var prefersStatusBarHidden: Bool { true }

    private func buildLayout() {
        titleLabel.text = "God of War"
        titleLabel.font = .boldSystemFont(ofSize: 44)
        titleLabel.textColor = .white
        titleLabel.textAlignment = .center

        subtitleLabel.text = "PlayStation 2  •  USA  •  SCUS-97399"
        subtitleLabel.font = .systemFont(ofSize: 16)
        subtitleLabel.textColor = UIColor(white: 0.75, alpha: 1.0)
        subtitleLabel.textAlignment = .center

        statusLabel.font = .boldSystemFont(ofSize: 17)
        statusLabel.textAlignment = .center
        statusLabel.numberOfLines = 0

        instructionsLabel.font = .systemFont(ofSize: 15)
        instructionsLabel.textColor = UIColor(white: 0.85, alpha: 1.0)
        instructionsLabel.textAlignment = .center
        instructionsLabel.numberOfLines = 0

        let scaleTitle = UILabel()
        scaleTitle.text = "Internal scale"
        scaleTitle.font = .systemFont(ofSize: 16)
        scaleTitle.textColor = .white
        scaleControl.addTarget(self, action: #selector(scaleChanged), for: .valueChanged)

        let dmc5Title = UILabel()
        dmc5Title.text = "DMC-style controls"
        dmc5Title.font = .systemFont(ofSize: 16)
        dmc5Title.textColor = .white
        dmc5Switch.addTarget(self, action: #selector(dmc5Changed), for: .valueChanged)

        var playConfig = UIButton.Configuration.filled()
        playConfig.title = "Play"
        playConfig.titleTextAttributesTransformer = UIConfigurationTextAttributesTransformer { incoming in
            var outgoing = incoming
            outgoing.font = .boldSystemFont(ofSize: 24)
            return outgoing
        }
        playConfig.baseBackgroundColor = UIColor(red: 0.62, green: 0.08, blue: 0.08, alpha: 1.0)
        playConfig.baseForegroundColor = .white
        playConfig.cornerStyle = .large
        playButton.configuration = playConfig
        playButton.addTarget(self, action: #selector(playTapped), for: .touchUpInside)

        footnoteLabel.text = "Quitting the game closes the app — there is no return to this menu yet."
        footnoteLabel.font = .systemFont(ofSize: 13)
        footnoteLabel.textColor = UIColor(white: 0.6, alpha: 1.0)
        footnoteLabel.textAlignment = .center
        footnoteLabel.numberOfLines = 0

        let scaleRow = UIStackView(arrangedSubviews: [scaleTitle, scaleControl])
        scaleRow.axis = .horizontal
        scaleRow.spacing = 16
        scaleRow.alignment = .center

        let dmc5Row = UIStackView(arrangedSubviews: [dmc5Title, dmc5Switch])
        dmc5Row.axis = .horizontal
        dmc5Row.spacing = 16
        dmc5Row.alignment = .center

        let settingsStack = UIStackView(arrangedSubviews: [scaleRow, dmc5Row])
        settingsStack.axis = .vertical
        settingsStack.spacing = 14
        settingsStack.alignment = .center

        let stack = UIStackView(arrangedSubviews: [
            titleLabel, subtitleLabel, statusLabel, instructionsLabel,
            settingsStack, playButton, footnoteLabel,
        ])
        stack.axis = .vertical
        stack.spacing = 14
        stack.alignment = .center
        stack.setCustomSpacing(4, after: titleLabel)
        stack.setCustomSpacing(20, after: instructionsLabel)
        stack.setCustomSpacing(20, after: settingsStack)
        stack.translatesAutoresizingMaskIntoConstraints = false

        // The menu is landscape on a phone, so the content may be taller
        // than the screen; let it scroll rather than clip.
        let scrollView = UIScrollView()
        scrollView.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(scrollView)
        scrollView.addSubview(stack)

        NSLayoutConstraint.activate([
            scrollView.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            scrollView.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor, constant: 24),
            scrollView.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor, constant: -24),
            scrollView.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor),

            stack.topAnchor.constraint(equalTo: scrollView.contentLayoutGuide.topAnchor, constant: 8),
            stack.leadingAnchor.constraint(equalTo: scrollView.contentLayoutGuide.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: scrollView.contentLayoutGuide.trailingAnchor),
            stack.bottomAnchor.constraint(equalTo: scrollView.contentLayoutGuide.bottomAnchor, constant: -8),
            stack.widthAnchor.constraint(equalTo: scrollView.frameLayoutGuide.widthAnchor),

            playButton.heightAnchor.constraint(equalToConstant: 56),
            playButton.widthAnchor.constraint(equalToConstant: 280),
        ])
    }

    // MARK: - Disc status

    @objc private func refreshDiscStatus() {
        if launching { return }
        if discReady {
            statusLabel.text = "Disc ready — SCUS_973.99 found."
            statusLabel.textColor = UIColor(red: 0.35, green: 0.85, blue: 0.45, alpha: 1.0)
            instructionsLabel.text = ""
            instructionsLabel.isHidden = true
            playButton.isEnabled = true
        } else {
            statusLabel.text = "Disc not found."
            statusLabel.textColor = UIColor(red: 1.0, green: 0.75, blue: 0.35, alpha: 1.0)
            instructionsLabel.text = "Copy the disc-usa folder into this app's Documents using the Files app, then reopen this app."
            instructionsLabel.isHidden = false
            playButton.isEnabled = false
        }
    }

    // MARK: - Settings

    @objc private func scaleChanged() {
        hwScale = scaleControl.selectedSegmentIndex == 1 ? 2 : 1
        applySettings()
    }

    @objc private func dmc5Changed() {
        dmc5Controls = dmc5Switch.isOn
        applySettings()
    }

    // The runtime reads these at boot. The runtime itself sets
    // PS2X_GS_HW_SCALE only when it is not already set (overwrite 0), so the
    // launcher's value, set here with overwrite 1, wins.
    private func applySettings() {
        setenv("PS2X_GS_HW_SCALE", hwScale == 2 ? "2" : "1", 1)
        setenv("TOBIICHI_DMC5_CONTROLS", dmc5Controls ? "1" : "0", 1)
    }

    // MARK: - Play

    @objc private func playTapped() {
        guard !launching, discReady, let elfPath = elfURL?.path else { return }
        launching = true
        playButton.isEnabled = false
        statusLabel.text = "Starting…"
        statusLabel.textColor = .white
        applySettings()
        // ps2_ios_run blocks on the main thread: it runs the game loop and
        // ends the process with _Exit when the game quits, so on a normal run
        // it never returns. If it does return, the boot failed.
        let result = elfPath.withCString { ps2_ios_run($0) }
        launching = false
        playButton.isEnabled = discReady
        statusLabel.text = "The game could not start (code \(result)). Check the disc folder and try again."
        statusLabel.textColor = UIColor(red: 1.0, green: 0.55, blue: 0.45, alpha: 1.0)
    }
}
