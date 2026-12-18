// swift-tools-version: 6.0
import PackageDescription
let package = Package(name: "ShengXuCore", platforms: [.iOS(.v17), .macOS(.v13)],
    products: [.library(name: "ShengXuCore", targets: ["ShengXuCore"])],
    targets: [.target(name: "ShengXuCore"), .testTarget(name: "ShengXuCoreTests", dependencies: ["ShengXuCore"])])
