import SwiftUI

struct SidebarView: View {
    @Environment(AppStore.self) private var store

    var body: some View {
        @Bindable var store = store

        List(selection: $store.selectedSessionID) {
            Section("Sessions") {
                if store.filteredSessions.isEmpty {
                    Text(store.searchText.isEmpty ? "No sessions yet" : "No matches")
                        .font(.callout)
                        .foregroundStyle(.tertiary)
                        .padding(.vertical, 2)
                }
                ForEach(store.filteredSessions) { session in
                    SessionRow(session: session, liveState: store.liveState(for: session.id))
                        .tag(session.id)
                        .contextMenu {
                            Button("Delete Session…", role: .destructive) {
                                store.pendingDeletion = session
                            }
                            .disabled(store.recording.sessionID == session.id)
                        }
                }
            }

            Section("Team") {
                if store.speakers.isEmpty {
                    Text("No voices enrolled")
                        .font(.callout)
                        .foregroundStyle(.tertiary)
                        .padding(.vertical, 2)
                }
                ForEach(store.speakers) { speaker in
                    Label {
                        Text(speaker.name)
                            .foregroundStyle(speaker.active ? .primary : .secondary)
                    } icon: {
                        Image(systemName: "waveform.circle.fill")
                            .foregroundStyle(speaker.active ? Color.accentColor : Color.secondary)
                    }
                    .help(speaker.active
                          ? "Enrolled from \(speaker.sampleCount) sample\(speaker.sampleCount == 1 ? "" : "s")"
                          : "Deactivated — won't be matched in new sessions")
                    .contextMenu {
                        Button("Reinforce \(speaker.name)'s Voice…") {
                            NotificationCenter.default.post(
                                name: .reinforceVoiceRequested, object: speaker.name
                            )
                        }
                        .disabled(store.recording.isBusy || store.enrollment.active)
                    }
                }
                // Speaker ids are Ints too, so without this they collide with the
                // session selection and light up whenever ids happen to match.
                .selectionDisabled()
            }
        }
        .listStyle(.sidebar)
        .searchable(text: $store.searchText, placement: .sidebar, prompt: "Search sessions")
        .navigationTitle("Notebook")
        .onChange(of: store.selectedSessionID) {
            Task { await store.loadDetail() }
        }
    }
}

private struct SessionRow: View {
    let session: SessionSummary
    let liveState: LiveSessionState

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(session.displayTitle)
                .font(.body)
                .lineLimit(1)
            HStack(spacing: 4) {
                if liveState == .recording {
                    Circle().fill(.red).frame(width: 6, height: 6)
                }
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
        }
        .padding(.vertical, 3)
    }

    /// Deliberately quiet: a finished session is the normal case and doesn't need
    /// a status badge announcing itself. Only unusual states get called out.
    private var subtitle: String {
        switch liveState {
        case .recording: return "Recording…"
        case .processing: return "Processing…"
        case .none: break
        }
        let when = session.startedDate.map {
            $0.formatted(date: .abbreviated, time: .shortened)
        } ?? "—"
        switch session.status {
        case "no_speech":
            return "\(when) · no speech"
        case "error":
            return "\(when) · didn't finish"
        case "transcribing", "structuring", "recording":
            return "\(when) · processing"
        default:
            let count = session.segmentCount
            return "\(when) · \(count) line\(count == 1 ? "" : "s")"
        }
    }
}
