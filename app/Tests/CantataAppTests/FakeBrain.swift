import Foundation
import Network
@testable import CantataCore

/// A brain on a loopback port that answers `session.create` and `live.start`
/// as the real one does. It records which Live model each session asked for
/// and counts the media (screen frames and voice) it gets.
@MainActor
final class FakeBrain {
    private(set) var liveStarts: [String] = []
    private(set) var sessions = 0
    private(set) var media = 0
    private(set) var port = 0
    private let listener: NWListener
    private var connections: [NWConnection] = []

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

    var url: String { "ws://127.0.0.1:\(port)/v1/session" }

    func stop() {
        listener.cancel()
        connections.forEach { $0.cancel() }
    }

    private func accept(_ c: NWConnection) {
        connections.append(c)
        c.start(queue: .main)
        receive(c)
    }

    private func receive(_ c: NWConnection) {
        c.receiveMessage { [weak self] data, _, _, error in
            MainActor.assumeIsolated {
                guard let self, error == nil, let data else { return }
                if let e = try? Envelope.decode(String(decoding: data, as: UTF8.self)) { self.answer(e, on: c) } else { self.media += 1 }
                self.receive(c)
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

/// Waits up to 5 s for `condition`, so a test never sleeps longer than it must.
@MainActor
func eventually(_ condition: @MainActor () -> Bool) async {
    let deadline = Date().addingTimeInterval(5)
    while !condition(), Date() < deadline { try? await Task.sleep(nanoseconds: 10_000_000) }
}
