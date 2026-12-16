import Foundation
import Testing
@testable import CantataCore

/// `open "name"`: the line instant commands send for "open Safari" and
/// "open the Downloads folder" (src/cantata/instant.py).
@Suite struct OpenCommandTests {
    @Test func parses() throws {
        #expect(CommandParser.parse("open \"Safari\"")?.command == .open(target: "Safari"))
        #expect(CommandParser.parse("open \"~/Projects\"")?.command == .open(target: "~/Projects"))
        #expect(CommandParser.parse("open \"\"")?.command == nil)
        #expect(CommandParser.parse("Open the app and click Send") == nil)  // prose
        let c = Command.open(target: "Safari")
        #expect(c.verb == "open" && c.isMutating && c.point == nil)
        var held = HeldState()
        #expect(try EventPlanner.plan(c, mapping: nil, held: &held).isEmpty)  // no input events
    }

    let home = "/Homes/me"
    let folders: Set<String> = ["/Homes/me", "/Homes/me/Downloads", "/Homes/me/Desktop", "/Homes/me/Projects", "/Applications"]
    let apps: [String: [String]] = [
        "/Applications": ["Safari.app", "Visual Studio Code.app", "Notes.txt", "Google Chrome.app",
                          "Microsoft Word.app", "Microsoft Office Word.app", "Chrome Remote Desktop.app"],
        "/System/Applications": ["System Settings.app", "Notes.app"],
        "/System/Applications/Utilities": ["Terminal.app"],
    ]

    /// As the client tries them, without the running apps in between.
    func resolve(_ name: String) -> OpenTarget? {
        OpenTarget.resolve(name, home: home, isFolder: { folders.contains($0) }, list: { apps[$0] ?? [] })
            ?? OpenTarget.resolveByEnding(name, home: home, list: { apps[$0] ?? [] })
    }

    @Test func resolvesFoldersAndApps() {
        #expect(resolve("downloads") == .folder(path: "/Homes/me/Downloads"))
        #expect(resolve("Desktop") == .folder(path: "/Homes/me/Desktop"))
        #expect(resolve("home") == .folder(path: "/Homes/me"))
        #expect(resolve("applications") == .folder(path: "/Applications"))
        #expect(resolve("~/Projects") == .folder(path: "/Homes/me/Projects"))
        #expect(resolve("~") == .folder(path: "/Homes/me"))
        #expect(resolve("safari") == .app(path: "/Applications/Safari.app"))
        #expect(resolve("visual studio code") == .app(path: "/Applications/Visual Studio Code.app"))
        #expect(resolve("System Settings") == .app(path: "/System/Applications/System Settings.app"))
        #expect(resolve("terminal.app") == .app(path: "/System/Applications/Utilities/Terminal.app"))
        #expect(resolve("Notes") == .app(path: "/System/Applications/Notes.app"))  // never Notes.txt
    }

    @Test func refusesFilesMissingThingsAndTraversal() {
        #expect(resolve("Nonexistent") == nil)
        #expect(resolve("") == nil)
        #expect(resolve("~/Projects/../../../etc") == nil)  // standardized, not a known folder
        #expect(resolve("/etc/passwd") == nil)  // only plain folders, never files
        #expect(resolve("~/Downloads/../Desktop") == .folder(path: "/Homes/me/Desktop"))
        #expect(resolve("Utilities/Terminal") == nil)  // app names have no slash
        #expect(resolve("~someone") == nil)
    }

    /// Speech names apps without the vendor ("open Chrome"): a unique app
    /// whose name ends in the spoken words opens; more than one does not.
    @Test func resolvesTheOneAppNamedWithoutItsVendor() {
        #expect(resolve("Chrome") == .app(path: "/Applications/Google Chrome.app"))
        #expect(resolve("chrome") == .app(path: "/Applications/Google Chrome.app"))
        #expect(resolve("code") == .app(path: "/Applications/Visual Studio Code.app"))
        #expect(resolve("Word") == nil)  // Microsoft Word and Microsoft Office Word
        #expect(resolve("rome") == nil)  // whole words only
        #expect(resolve("Google") == nil)  // the end of the name, never the start
        #expect(resolve("Settings") == .app(path: "/System/Applications/System Settings.app"))
        // Exact names never reach it: open "Finder" finds the running Finder first.
        #expect(OpenTarget.resolve("Chrome", home: home, isFolder: { _ in false }, list: { apps[$0] ?? [] }) == nil)
        #expect(resolve("~/Chrome") == nil && resolve("x/chrome") == nil)
        #expect(OpenTarget.resolveByEnding("desktop", home: home, list: { _ in ["Chrome Remote Desktop.app"] }) == nil)
    }
}
