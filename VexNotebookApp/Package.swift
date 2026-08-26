// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "VexNotebookApp",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "VexNotebookApp",
            path: "Sources/VexNotebookApp"
        )
    ]
)
