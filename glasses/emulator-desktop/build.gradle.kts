// WS-H emulator-desktop (D11): Compose Desktop HUD emulator (PLAN §3.8, hud.md §11).
//   ./gradlew :emulator-desktop:run --args="--connect ws://127.0.0.1:7400/v1/ws --token T"
//   ./gradlew :emulator-desktop:run --args="--replay runs/hud.jsonl --out runs/replay"   (headless)
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.kotlin.jvm)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
    application
}

val composeVersion = libs.versions.compose.multiplatform.get() // PLAN §4.2 pin (gradle/libs.versions.toml)
val repoRoot = rootDir.parentFile
val osName = System.getProperty("os.name").lowercase()
val arch = if (System.getProperty("os.arch").contains("aarch64")) "arm64" else "x64"
val composeTarget = when {
    osName.contains("mac") -> "macos-$arch"
    osName.contains("win") -> "windows-x64"
    else -> "linux-$arch"
}

java { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }

dependencies {
    implementation(project(":hud-session"))   // the APK's session, link and InputFsm (S1)
    implementation("org.jetbrains.compose.desktop:desktop-jvm-$composeTarget:$composeVersion")
    testImplementation(kotlin("test-junit"))
    testImplementation(libs.junit)
    testImplementation(libs.ktor.server.cio)
    testImplementation(libs.ktor.server.websockets)
}

application { mainClass.set("edith.emulator.MainKt") }

tasks.named<JavaExec>("run") { workingDir = repoRoot }

tasks.test {
    maxHeapSize = "1g"
    systemProperty("edith.repoRoot", repoRoot.absolutePath)
    systemProperty("java.awt.headless", "true")
    testLogging {
        events("passed", "failed", "skipped")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}
