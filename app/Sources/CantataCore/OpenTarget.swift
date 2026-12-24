import Foundation

/// What `open "name"` means on this Mac: a plain folder or an app.
///
/// Pure: the file system is injected, so tests need no real apps. Paths
/// resolve only to existing plain folders (never a file, a package or a
/// program); names resolve to a well-known home folder ("downloads",
/// "desktop") or to `<name>.app` in the usual application folders,
/// case-insensitively (`resolveByEnding` tries "Chrome" for Google Chrome
/// last). The client opens folders in Finder and apps with
/// NSWorkspace; nothing here launches anything.
public enum OpenTarget: Equatable, Sendable {
    case folder(path: String)
    case app(path: String)

    /// Spoken folder names -> path under the home folder ("" = home itself),
    /// or an absolute path.
    public static let folders: [String: String] = [
        "home": "", "home folder": "", "desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
        "pictures": "Pictures", "music": "Music", "movies": "Movies", "public": "Public",
        "applications": "/Applications",
    ]

    public static func appDirectories(home: String) -> [String] {
        ["/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
         home + "/Applications"]
    }

    /// - Parameters:
    ///   - isFolder: true when `path` is an existing plain folder (not a package).
    ///   - list: the entry names of a directory.
    public static func resolve(_ name: String, home: String, isFolder: (String) -> Bool,
                               list: (String) -> [String]) -> OpenTarget? {
        let n = name.trimmingCharacters(in: .whitespaces)
        guard !n.isEmpty, !n.contains("\0") else { return nil }
        if n.hasPrefix("/") || n == "~" || n.hasPrefix("~/") {
            let raw = n.hasPrefix("~") ? home + n.dropFirst() : n
            let path = (raw as NSString).standardizingPath
            return isFolder(path) ? .folder(path: path) : nil
        }
        let low = n.lowercased()
        if let sub = folders[low] {
            let path = sub.hasPrefix("/") ? sub : sub.isEmpty ? home : home + "/" + sub
            if isFolder(path) { return .folder(path: path) }
        }
        guard !n.contains("/") else { return nil }
        let want = low.hasSuffix(".app") ? low : low + ".app"
        for dir in appDirectories(home: home) {
            if let hit = list(dir).first(where: { $0.lowercased() == want }) { return .app(path: dir + "/" + hit) }
        }
        return nil
    }

    /// Speech drops the vendor ("Chrome" for Google Chrome): the one app in
    /// the app folders whose name ends in the spoken words. Two such apps
    /// open neither. Tried last, after `resolve` and a running app of that
    /// exact name (Finder lives outside the app folders; Path Finder must
    /// not answer for it).
    public static func resolveByEnding(_ name: String, home: String, list: (String) -> [String]) -> OpenTarget? {
        let low = name.trimmingCharacters(in: .whitespaces).lowercased()
        guard !low.isEmpty, !low.contains("/"), !low.contains("\0"), !low.hasPrefix("~"), folders[low] == nil else { return nil }
        let dirs = appDirectories(home: home)
        let tail = " " + (low.hasSuffix(".app") ? low : low + ".app")
        var found: [String: String] = [:]  // lowercased name -> first path
        for dir in dirs {
            for hit in list(dir) where hit.lowercased().hasSuffix(tail) && found[hit.lowercased()] == nil {
                found[hit.lowercased()] = dir + "/" + hit
            }
        }
        return found.count == 1 ? found.values.first.map { .app(path: $0) } : nil
    }
}
