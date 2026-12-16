import MiniSkydiveKit
import SwiftUI

struct HistoryWindowView: View {
    @ObservedObject var vm: MiniSkydiveViewModel

    var body: some View {
        VStack(spacing: 0) {
            if vm.tasks.isEmpty {
                ContentUnavailableView(
                    "No Session History Yet",
                    systemImage: "clock.arrow.circlepath",
                    description: Text("Speak or enter a request in the Floating Bar to see live tasks and execution notes here.")
                )
            } else {
                List(vm.tasks) { task in
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text(task.title)
                                .font(.headline)
                                .lineLimit(2)
                            Spacer()
                            Text(task.state.uppercased())
                                .font(.caption.weight(.semibold))
                                .padding(.horizontal, 8)
                                .padding(.vertical, 2)
                                .background(Capsule().fill(badgeColor(task.state).opacity(0.18)))
                                .foregroundStyle(badgeColor(task.state))
                        }

                        if !task.notes.isEmpty {
                            VStack(alignment: .leading, spacing: 3) {
                                ForEach(Array(task.notes.enumerated()), id: \.offset) { _, note in
                                    Text("• \(note)")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                        .textSelection(.enabled)
                                }
                            }
                        }
                    }
                    .padding(.vertical, 4)
                }
            }
        }
        .frame(minWidth: 480, minHeight: 400)
    }

    private func badgeColor(_ state: String) -> Color {
        switch state {
        case "active": return .blue
        case "done": return .green
        default: return .orange
        }
    }
}
