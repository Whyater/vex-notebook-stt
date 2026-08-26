import SwiftUI

struct NewRecordingSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(AppStore.self) private var store
    @State private var title = ""
    @FocusState private var titleFocused: Bool

    let onStart: (String?) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 6) {
                Text("New Recording")
                    .font(.title2.weight(.semibold))
                Text("Give the session a name so it's easy to find later.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
            .padding(.bottom, 18)

            TextField("Session name", text: $title, prompt: Text("Drivetrain gear ratio test"))
                .textFieldStyle(.roundedBorder)
                .controlSize(.large)
                .focused($titleFocused)
                .onSubmit(start)

            if store.speakers.isEmpty {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "person.crop.circle.badge.questionmark")
                        .foregroundStyle(.secondary)
                    Text("No voices are enrolled yet, so lines will show as “Unknown.” "
                         + "You can enroll your team any time from the File menu.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.top, 12)
            }

            Spacer(minLength: 20)

            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button("Start Recording", action: start)
                    .keyboardShortcut(.defaultAction)
                    .buttonStyle(.borderedProminent)
                    .disabled(store.isStarting)
            }
            .controlSize(.large)
        }
        .padding(24)
        .frame(width: 460)
        .onAppear { titleFocused = true }
    }

    private func start() {
        let trimmed = title.trimmingCharacters(in: .whitespaces)
        onStart(trimmed.isEmpty ? nil : trimmed)
        dismiss()
    }
}

struct EnrollVoiceSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(AppStore.self) private var store
    @State private var name = ""
    @State private var existingName: String?
    @State private var condition: VoiceCondition = VoiceCondition.all[0]
    @FocusState private var nameFocused: Bool

    /// Preselects someone when opened from the sidebar.
    var reinforcing: String? = nil

    private var isReinforcing: Bool { existingName != nil }
    private var targetName: String {
        existingName ?? name.trimmingCharacters(in: .whitespaces)
    }

    private var script: String {
        isReinforcing
            ? "Have \(targetName) talk the way they sound right now — about fifteen seconds. "
              + "Reading a few sentences about what you're building is plenty."
            : "Talk about what you're building for about fifteen seconds. Speak the way you "
              + "normally would in the shop, not slower or clearer than usual."
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 6) {
                Text(isReinforcing ? "Reinforce a Voice" : "Enroll a Voice")
                    .font(.title2.weight(.semibold))
                Text(isReinforcing
                     ? "Add how someone sounds today, without disturbing their usual profile."
                     : "Teach the notebook who's who, so transcripts get named automatically.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
            .padding(.bottom, 18)

            if store.enrollment.processing {
                processingState
            } else if store.enrollment.active {
                recordingState
            } else {
                setupState
            }

            if let error = store.enrollment.error {
                Text(error)
                    .font(.callout)
                    .foregroundStyle(.orange)
                    .padding(.top, 12)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(24)
        .frame(width: 480)
        .onAppear {
            existingName = reinforcing
            nameFocused = reinforcing == nil
            if reinforcing != nil { condition = VoiceCondition.all[1] }
        }
        .onDisappear {
            Task {
                // Closing the sheet mid-recording must release the microphone, or the
                // engine stays "enrolling" forever and Record is permanently disabled.
                await store.cancelEnrollmentIfActive()
                await store.dismissEnrollmentError()
            }
        }
    }

    private var setupState: some View {
        VStack(alignment: .leading, spacing: 0) {
            if store.speakers.isEmpty {
                nameField
            } else {
                Picker("Who", selection: $existingName) {
                    Text("Someone new…").tag(String?.none)
                    ForEach(store.speakers) { speaker in
                        Text(speaker.name).tag(String?.some(speaker.name))
                    }
                }
                .pickerStyle(.menu)
                .labelsHidden()
                .controlSize(.large)

                if !isReinforcing {
                    nameField.padding(.top, 10)
                }
            }

            if isReinforcing {
                Text("How do they sound right now?")
                    .font(.subheadline.weight(.medium))
                    .padding(.top, 16)
                Picker("Condition", selection: $condition) {
                    ForEach(VoiceCondition.all) { Text($0.title).tag($0) }
                }
                .pickerStyle(.menu)
                .labelsHidden()
                .controlSize(.large)
                .padding(.top, 4)
                Text(condition.blurb)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(.top, 2)
            }

            Text(script)
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 14)

            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button(isReinforcing ? "Start" : "Start Recording", action: begin)
                    .keyboardShortcut(.defaultAction)
                    .buttonStyle(.borderedProminent)
                    .disabled(targetName.isEmpty || store.isStarting)
            }
            .controlSize(.large)
            .padding(.top, 22)
        }
    }

    private var nameField: some View {
        TextField("Name", text: $name, prompt: Text("Abyan"))
            .textFieldStyle(.roundedBorder)
            .controlSize(.large)
            .focused($nameFocused)
            .onSubmit(begin)
    }

    private var recordingState: some View {
        VStack(spacing: 16) {
            HStack(spacing: 10) {
                Circle().fill(.red).frame(width: 10, height: 10)
                Text(store.enrollment.clock)
                    .font(.system(.title, design: .rounded).monospacedDigit())
            }
            Text("Listening to \(store.enrollment.name ?? "you")… keep talking.")
                .font(.callout)
                .foregroundStyle(.secondary)
            HStack(spacing: 10) {
                Button("Cancel") {
                    Task {
                        await store.cancelEnrollmentIfActive()
                        dismiss()
                    }
                }
                Button("Done") { Task { await store.stopEnrollment() } }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
            }
            .controlSize(.large)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 10)
    }

    private var processingState: some View {
        VStack(spacing: 14) {
            ProgressView()
            Text("Building the voice profile…")
                .font(.callout)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 24)
        .task {
            // Close once the engine reports it's finished.
            while store.enrollment.processing {
                try? await Task.sleep(for: .milliseconds(500))
                await store.refreshLiveStatus()
            }
            if store.enrollment.error == nil {
                await store.refresh()
                dismiss()
            }
        }
    }

    private func begin() {
        let target = targetName
        guard !target.isEmpty else { return }
        let label = isReinforcing ? condition.id : "default"
        Task { await store.startEnrollment(name: target, label: label) }
    }
}
