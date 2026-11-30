import AppKit
import QuartzCore

/// The desktop pet: an always-on-top cat that plays frames from a sprite sheet. A click pets it (it plays);
/// a double click opens the work window. Sheets live in Resources/pets/<skin>.png: 7 rows (states, in `PetState` order) of square
/// frames, left to right; a fully transparent frame ends a row early.
enum PetState: Int, CaseIterable {
    case idle, play, sleep, running, attention, complete, drag
    /// Seconds per frame.
    var frameTime: Double {
        switch self {
        case .idle: return 0.7
        case .sleep: return 0.9
        case .running: return 0.25
        case .attention: return 0.42
        case .complete: return 0.33
        case .play: return 0.38
        case .drag: return 0.3
        }
    }
}

enum PetSkin: String, CaseIterable {
    case ragdoll, golden
    var title: String { self == .ragdoll ? L("布偶猫") : L("金渐层") }
    static let key = "petSkin"
    static var saved: PetSkin { PetSkin(rawValue: UserDefaults.standard.string(forKey: key) ?? "") ?? .ragdoll }
}

final class PetView: NSView {
    var onDoubleClick: (() -> Void)?
    var onMenu: ((NSEvent) -> Void)?
    private let sprite = CALayer()
    private var frames: [[CGImage]] = []
    private var timer: Timer?
    private var frameIndex = 0
    /// What the Host says (idle / sleep / running / attention); transient states play over it.
    private(set) var base: PetState = .idle
    private var transient: PetState?
    private var transientUntil: Date?
    private var dragStart: NSPoint?
    private var windowStart: NSPoint?
    private var dragged = false

    init(frame: NSRect, skin: PetSkin) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.backgroundColor = .clear
        sprite.frame = bounds
        sprite.contentsGravity = .resizeAspect
        sprite.magnificationFilter = .linear
        layer?.addSublayer(sprite)
        setSkin(skin)
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    var current: PetState { transient ?? base }

    func setSkin(_ skin: PetSkin) {
        frames = Self.load(skin)
        frameIndex = 0
        restartTimer()
    }

    /// Crop the sheet into rows of frames, stopping each row at its first fully transparent frame.
    static func load(_ skin: PetSkin) -> [[CGImage]] {
        guard let url = Bundle.main.resourceURL?.appendingPathComponent("pets/\(skin.rawValue).png"),
              let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let sheet = CGImageSourceCreateImageAtIndex(source, 0, nil) else { return [] }
        let cell = sheet.height / PetState.allCases.count
        guard cell > 0 else { return [] }
        let columns = sheet.width / cell
        return PetState.allCases.map { state in
            var row: [CGImage] = []
            for column in 0..<columns {
                guard let image = sheet.cropping(to: CGRect(x: column * cell, y: state.rawValue * cell, width: cell, height: cell)),
                      !isBlank(image) else { break }
                row.append(image)
            }
            return row
        }
    }

    private static func isBlank(_ image: CGImage) -> Bool {
        let side = 16
        var pixels = [UInt8](repeating: 0, count: side * side * 4)
        guard let context = CGContext(data: &pixels, width: side, height: side, bitsPerComponent: 8, bytesPerRow: side * 4,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
        context.draw(image, in: CGRect(x: 0, y: 0, width: side, height: side))
        return !stride(from: 3, to: pixels.count, by: 4).contains { pixels[$0] > 16 }
    }

    func setBase(_ state: PetState) {
        guard state != base else { return }
        base = state
        if transient == nil { frameIndex = 0; restartTimer() }
    }

    /// Play a state over the base one: for `duration` seconds, or once through when nil.
    func play(_ state: PetState, duration: Double? = nil) {
        transient = state
        let count = max(1, frames[safe: state.rawValue]?.count ?? 1)
        transientUntil = Date().addingTimeInterval(duration ?? Double(count) * state.frameTime)
        frameIndex = 0
        restartTimer()
    }

    private func endTransient() { transient = nil; transientUntil = nil; frameIndex = 0; restartTimer() }

    private func restartTimer() {
        timer?.invalidate()
        show()
        timer = Timer.scheduledTimer(withTimeInterval: current.frameTime, repeats: true) { [weak self] _ in self?.advance() }
    }

    private func advance() {
        if let until = transientUntil, Date() >= until, current != .drag { endTransient(); return }
        frameIndex += 1
        show()
    }

    private func show() {
        guard let row = frames[safe: current.rawValue], !row.isEmpty else { sprite.contents = nil; return }
        CATransaction.begin(); CATransaction.setDisableActions(true)
        sprite.contents = row[frameIndex % row.count]
        CATransaction.commit()
    }

    override func mouseDown(with event: NSEvent) {
        dragStart = NSEvent.mouseLocation; windowStart = window?.frame.origin; dragged = false
    }
    override func mouseDragged(with event: NSEvent) {
        guard let start = dragStart, let origin = windowStart else { return }
        let now = NSEvent.mouseLocation
        if !dragged, abs(now.x - start.x) + abs(now.y - start.y) > 3 {
            dragged = true
            transient = .drag; transientUntil = nil; frameIndex = 0; restartTimer()
        }
        window?.setFrameOrigin(NSPoint(x: origin.x + now.x - start.x, y: origin.y + now.y - start.y))
    }
    override func mouseUp(with event: NSEvent) {
        if dragged {
            endTransient()
            (window as? PetWindow)?.rememberPosition()
        } else {
            play(.play, duration: max(1.2, Double(frames[safe: PetState.play.rawValue]?.count ?? 4) * PetState.play.frameTime * 2))
            if event.clickCount >= 2 { onDoubleClick?() }
        }
        dragStart = nil
    }
    override func rightMouseDown(with event: NSEvent) { onMenu?(event) }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

private extension Array {
    subscript(safe index: Int) -> Element? { indices.contains(index) ? self[index] : nil }
}

final class PetWindow: NSPanel {
    let pet: PetView
    private static let positionKey = "petOrigin"
    private let openAction: () -> Void
    private let hideAction: () -> Void
    /// Called after the skin changes so other menus can update their check marks.
    var onSkinChange: ((PetSkin) -> Void)?

    init(open: @escaping () -> Void, hide: @escaping () -> Void) {
        openAction = open; hideAction = hide
        let size = NSSize(width: 112, height: 112)
        pet = PetView(frame: NSRect(origin: .zero, size: size), skin: PetSkin.saved)
        super.init(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel],
                   backing: .buffered, defer: false)
        isOpaque = false; backgroundColor = .clear; hasShadow = false
        level = .floating
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        isMovable = false
        contentView = pet
        pet.onDoubleClick = open
        pet.onMenu = { [weak self] event in
            guard let self else { return }
            NSMenu.popUpContextMenu(self.menu(), with: event, for: self.pet)
        }
        placeInitially()
    }
    override var canBecomeKey: Bool { false }

    private func menu() -> NSMenu {
        let menu = NSMenu()
        let open = NSMenuItem(title: L("打开工作窗口"), action: #selector(menuOpen), keyEquivalent: ""); open.target = self
        menu.addItem(open)
        menu.addItem(.separator())
        for skin in PetSkin.allCases {
            let entry = NSMenuItem(title: skin.title, action: #selector(menuSkin(_:)), keyEquivalent: "")
            entry.target = self; entry.representedObject = skin.rawValue
            entry.state = skin == PetSkin.saved ? .on : .off
            menu.addItem(entry)
        }
        menu.addItem(.separator())
        let hide = NSMenuItem(title: L("隐藏桌宠"), action: #selector(menuHide), keyEquivalent: ""); hide.target = self
        menu.addItem(hide)
        return menu
    }
    @objc func menuOpen() { openAction() }
    @objc func menuHide() { hideAction() }
    @objc func menuSkin(_ sender: NSMenuItem) {
        if let raw = sender.representedObject as? String, let skin = PetSkin(rawValue: raw) { setSkin(skin) }
    }
    func setSkin(_ skin: PetSkin) {
        UserDefaults.standard.set(skin.rawValue, forKey: PetSkin.key)
        pet.setSkin(skin)
        onSkinChange?(skin)
    }

    private func placeInitially() {
        if let saved = UserDefaults.standard.string(forKey: Self.positionKey) {
            let point = NSPointFromString(saved)
            if NSScreen.screens.contains(where: { $0.visibleFrame.insetBy(dx: -10, dy: -10).contains(point) }) { setFrameOrigin(point); return }
        }
        let area = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1200, height: 800)
        setFrameOrigin(NSPoint(x: area.maxX - frame.width - 40, y: area.minY + 4))
    }
    func rememberPosition() { UserDefaults.standard.set(NSStringFromPoint(frame.origin), forKey: Self.positionKey) }

    func start() { orderFrontRegardless() }
    func stop() { orderOut(nil) }
}
