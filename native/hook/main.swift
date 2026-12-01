// attention-hook: Claude Code's hook for the terminals Attention starts (UserPromptSubmit, Stop, StopFailure).
// The same contract as src/attention/agents/terminal_hook.py, as a tiny program, so a hook takes milliseconds
// instead of starting the whole backend:
//   - reads the hook's JSON from stdin (at most 256 KB) and appends it to the session's hook log as one line;
//   - for UserPromptSubmit only, under the log's lock, matches the Host's pending note (same prompt, not expired)
//     and prints the note's output, marking the line as the Host's own delivery.
// A turn ending never waits for the lock: it is written straight away. Never prints anything else.
import Foundation

let limit = 256 * 1024
let lockWait: TimeInterval = 5

func ownerPrivate(_ fd: Int32) -> Bool {
    var info = stat()
    guard fstat(fd, &info) == 0 else { return false }
    return (info.st_mode & S_IFMT) == S_IFREG && info.st_uid == getuid() && (info.st_mode & 0o077) == 0
}

func normalized(_ value: Any?) -> String? {
    guard let text = value as? String else { return nil }
    return text.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
}

func append(_ payload: [String: Any], to log: String) -> Bool {
    guard let data = try? JSONSerialization.data(withJSONObject: payload), var line = String(data: data, encoding: .utf8) else { return false }
    line += "\n"
    let fd = open(log, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW, 0o600)
    guard fd >= 0 else { return false }
    defer { close(fd) }
    guard ownerPrivate(fd) else { return false }
    let bytes = Array(line.utf8)
    return bytes.withUnsafeBufferPointer { write(fd, $0.baseAddress, $0.count) } == bytes.count
}

/// The lock, or nil after `lockWait` seconds: a stuck holder must never hold the turn up.
func lockFile(_ path: String) -> Int32? {
    let fd = open(path, O_CREAT | O_RDWR | O_NOFOLLOW, 0o600)
    guard fd >= 0 else { return nil }
    guard ownerPrivate(fd) else { close(fd); return nil }
    let deadline = Date().addingTimeInterval(lockWait)
    while flock(fd, LOCK_EX | LOCK_NB) != 0 {
        if Date() >= deadline { close(fd); return nil }
        usleep(20_000)
    }
    return fd
}

func run() -> Int32 {
    guard CommandLine.arguments.count == 2 else { return 1 }
    let log = CommandLine.arguments[1]
    let base = (log as NSString).deletingPathExtension
    let input = FileHandle.standardInput.readData(ofLength: limit + 1)
    guard input.count <= limit, var payload = (try? JSONSerialization.jsonObject(with: input)) as? [String: Any] else { return 0 }
    // Local receipts, never accepted from the caller.
    payload.removeValue(forKey: "attention_delivery_id")
    payload.removeValue(forKey: "attention_host_prompt")
    guard payload["hook_event_name"] as? String == "UserPromptSubmit" else {
        return append(payload, to: log) ? 0 : 1
    }
    var output: Any? = nil
    let lock = lockFile(base + ".lock")
    defer { if let lock = lock { close(lock) } }
    if lock != nil {
        let pending = base + ".pending.json"
        let fd = open(pending, O_RDONLY | O_NOFOLLOW)
        if fd >= 0 {
            let valid = ownerPrivate(fd)
            let data = valid ? FileHandle(fileDescriptor: fd, closeOnDealloc: false).readData(ofLength: limit + 1) : Data()
            close(fd)
            if valid, data.count <= limit, let note = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                let now = Date().timeIntervalSince1970
                let expires = (note["expires_at"] as? NSNumber)?.doubleValue
                if let expires = expires, expires.isFinite, now <= expires, expires <= now + 300 {
                    let session = note["session_id"]
                    if normalized(payload["prompt"]) == note["prompt"] as? String,
                       session == nil || session is NSNull || (payload["session_id"] as? String) == (session as? String),
                       let delivery = note["delivery_id"] as? String {
                        output = note["output"]
                        payload["attention_delivery_id"] = delivery
                        payload["attention_host_prompt"] = true
                        unlink(pending)
                    }
                } else {
                    unlink(pending)
                }
            }
        }
    }
    guard append(payload, to: log) else { return 1 }
    if let output = output, !(output is NSNull),
       let data = try? JSONSerialization.data(withJSONObject: output, options: [.fragmentsAllowed]),
       let text = String(data: data, encoding: .utf8) {
        print(text)
    }
    return 0
}

exit(run())
