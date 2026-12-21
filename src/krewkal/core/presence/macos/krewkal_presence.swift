// krewkal-presence: asks macOS for device-owner authentication (Touch ID, Apple Watch
// or the account password) through the LocalAuthentication framework.
//
// Contract: docs/contracts/human-presence.md section 3.1.
//
// Usage:
//   krewkal-presence --probe     report whether the policy can be evaluated; never prompts
//   krewkal-presence --check     read the reason text from stdin (at most 4096 bytes),
//                                show the OS prompt with it, wait up to 120 s
//
// Output: exactly one word on stdout.
//   ok (exit 0), failed (exit 1), cancelled (exit 2), unavailable (exit 3),
//   timeout (exit 4), usage (exit 64). "available" (exit 0) for --probe.
//
// The helper never reads a y/n answer and has no way to report success other than a
// completed LAContext evaluation. Compiled at install time with swiftc; signed and
// notarized in release builds.

import Foundation
import LocalAuthentication

func finish(_ word: String, _ code: Int32) -> Never {
    FileHandle.standardOutput.write((word + "\n").data(using: .utf8)!)
    exit(code)
}

let arguments = CommandLine.arguments
if arguments.count != 2 {
    finish("usage", 64)
}

let context = LAContext()
context.touchIDAuthenticationAllowableReuseDuration = 0
var probeError: NSError?
let canEvaluate = context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &probeError)

if arguments[1] == "--probe" {
    if canEvaluate {
        finish("available", 0)
    }
    finish("unavailable", 3)
}

if arguments[1] != "--check" {
    finish("usage", 64)
}

let input = FileHandle.standardInput.readDataToEndOfFile()
if input.count == 0 || input.count > 4096 {
    finish("usage", 64)
}
guard let rawReason = String(data: input, encoding: .utf8) else {
    finish("usage", 64)
}
let reason = rawReason.trimmingCharacters(in: .whitespacesAndNewlines)
if reason.isEmpty {
    finish("usage", 64)
}
if !canEvaluate {
    finish("unavailable", 3)
}

final class Outcome: @unchecked Sendable {
    var word = "failed"
    var code: Int32 = 1
}

let outcome = Outcome()
let done = DispatchSemaphore(value: 0)

context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { success, error in
    if success {
        outcome.word = "ok"
        outcome.code = 0
    } else if let laError = error as? LAError {
        switch laError.code {
        case .userCancel, .appCancel, .systemCancel, .userFallback:
            outcome.word = "cancelled"
            outcome.code = 2
        case .passcodeNotSet, .notInteractive:
            outcome.word = "unavailable"
            outcome.code = 3
        default:
            outcome.word = "failed"
            outcome.code = 1
        }
    }
    done.signal()
}

if done.wait(timeout: .now() + 120) == .timedOut {
    context.invalidate()
    finish("timeout", 4)
}
finish(outcome.word, outcome.code)
