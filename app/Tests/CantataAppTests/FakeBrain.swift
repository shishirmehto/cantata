import Foundation
import Network
@testable import CantataApp
@testable import CantataClient
@testable import CantataCore

/// A brain on a loopback port that answers `session.create` and `live.start`
/// as the real one does. It records which Live model each session asked for
/// and counts the media (screen frames and voice) it gets.
@MainActor
final class FakeBrain {
    private(set) var liveStarts: [String] = []
    private(set) var sessions = 0
    var media: Int { frames.count }
    private(set) var port = 0
    /// Connections with something left to read: a client's last frames come before the end of its connection.
    /// The app's check for a listening port opens none, because it never gets to a WebSocket.
    var openConnections: Int { open.count }
    /// How long each message lies unread, as on a slow machine.
    var readsAfter = 0.0
    private weak var app: AppState?
    /// The clock of each connection's session, which stamps what it sends.
    private var clocks: [ObjectIdentifier: SessionClock] = [:]
    private var frames: [Frame] = []
    private let listener: NWListener
    private var connections: [NWConnection] = []
    private var open: Set<ObjectIdentifier> = []

    init() async throws {
        let ws = NWParameters.tcp
        ws.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any)
        ws.defaultProtocolStack.applicationProtocols.insert(NWProtocolWebSocket.Options(), at: 0)
        listener = try NWListener(using: ws)
        listener.newConnectionHandler = { [weak self] c in MainActor.assumeIsolated { self?.accept(c) } }
        listener.start(queue: .main)
        await eventually { self.listener.port.map { $0.rawValue != 0 } ?? false }
        port = Int(listener.port?.rawValue ?? 0)
    }

    private var url: String { "ws://127.0.0.1:\(port)/v1/session" }

    /// The app's next sessions are with this brain.
    func serve(_ s: AppState) {
        app = s
        s.brainURL = url
    }

    func stop() {
        listener.cancel()
        connections.forEach { $0.cancel() }
    }

    struct Frame {
        let connection: ObjectIdentifier
        let seq: UInt32
        /// On the clock of the connection's session.
        var sent: Double
    }

    /// The time now on the clock of each connection's session.
    func now() -> [ObjectIdentifier: Double] { clocks.mapValues { $0.now() } }

    /// Frames that were sent after `time`, however late they were read. All of them on a
    /// connection that came later, or whose clock is not known.
    func frames(sentAfter time: [ObjectIdentifier: Double]) -> [Frame] {
        frames.filter { $0.sent > time[$0.connection] ?? -.infinity }
    }

    private func accept(_ c: NWConnection) {
        connections.append(c)
        let id = ObjectIdentifier(c)
        clocks[id] = app?.session?.clock
        c.stateUpdateHandler = { [weak self] state in
            if state == .ready { MainActor.assumeIsolated { _ = self?.open.insert(id) } }
        }
        c.start(queue: .main)
        receive(c)
    }

    private func receive(_ c: NWConnection) {
        let id = ObjectIdentifier(c)
        c.receiveMessage { [weak self] data, _, _, error in
            DispatchQueue.main.asyncAfter(deadline: .now() + (MainActor.assumeIsolated { self?.readsAfter } ?? 0)) {
                MainActor.assumeIsolated {
                    guard let self else { return }
                    guard error == nil, let data else {  // closed by the client, or lost
                        self.open.remove(id)
                        return
                    }
                    if let e = try? Envelope.decode(String(decoding: data, as: UTF8.self)) {
                        // A picture carries the time it was taken. The message right after it is stamped as it is sent.
                        if e.type == EventType.mediaFrameMeta, let i = self.frames.lastIndex(where: { $0.connection == id }) {
                            self.frames[i].sent = e.ts
                        }
                        self.answer(e, on: c)
                    } else {
                        let f = try? MediaFrame.decode(data)
                        self.frames.append(Frame(connection: id, seq: f?.seq ?? 0, sent: f?.ts ?? .infinity))
                    }
                    self.receive(c)
                }
            }
        }
    }

    private func answer(_ e: Envelope, on c: NWConnection) {
        switch e.type {
        case EventType.sessionCreate:
            sessions += 1
            send(EventType.sessionCreated, ["session": .string("s\(sessions)")], on: c)
        case EventType.liveStart:
            let provider = (try? e.payload(LiveStart.self))?.provider ?? ""
            liveStarts.append(provider)
            send(EventType.liveState, ["on": .bool(true), "provider": .string(provider), "fps": .number(4)], on: c)
        default: break
        }
    }

    private func send(_ type: String, _ data: JSONValue, on c: NWConnection) {
        guard let text = try? Envelope(type: type, ts: 0, data: data).encoded() else { return }
        let frame = NWConnection.ContentContext(identifier: type, metadata: [NWProtocolWebSocket.Metadata(opcode: .text)])
        c.send(content: Data(text.utf8), contentContext: frame, completion: .idempotent)
    }
}

/// Waits up to `seconds` for `condition`, so a test never sleeps longer than it must.
@MainActor
func eventually(within seconds: Double = 5, _ condition: @MainActor () -> Bool) async {
    let deadline = Date().addingTimeInterval(seconds)
    while !condition(), Date() < deadline { try? await Task.sleep(nanoseconds: 10_000_000) }
}
