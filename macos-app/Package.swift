// swift-tools-version: 5.10
import PackageDescription

let package = Package(
    name: "FotoBackup",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .executable(name: "FotoBackup", targets: ["FotoBackup"])
    ],
    targets: [
        .executableTarget(
            name: "FotoBackup",
            path: "Sources/FotoBackup"
        ),
        .testTarget(
            name: "FotoBackupTests",
            dependencies: ["FotoBackup"],
            path: "Tests/FotoBackupTests"
        )
    ]
)
