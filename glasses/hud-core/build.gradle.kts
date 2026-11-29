// WS-H hud-core (D11): protocol models, WS client, layout math, HudRenderer, Glyphs, B612, lints.
// PLAN §3.7–§3.8, docs/spec/hud.md. KMP commonMain + jvm + android (the android target was added
// by WS-G for D12, see docs/requests/g.md; app-android consumes it).
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.kotlin.multiplatform)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
    alias(libs.plugins.android.library)
}

// Pins live in gradle/libs.versions.toml (PLAN §4.2: Compose Multiplatform 1.9.3, skiko 0.9.22.2, Ktor 3.3.3).
val repoRoot = rootDir.parentFile

kotlin {
    jvm { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }
    androidTarget { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }
    sourceSets {
        commonMain.dependencies {
            api(libs.compose.runtime)
            api(libs.compose.ui)
            api(libs.compose.foundation)
            api(libs.serialization.json)
            api(libs.coroutines.core)
            api(libs.ktor.client.core)
            api(libs.ktor.client.websockets)
        }
        jvmMain.dependencies {
            api(libs.ktor.client.okhttp)
        }
        jvmTest.dependencies {
            implementation(kotlin("test-junit"))
            implementation(libs.junit)
            runtimeOnly(libs.skiko.runtime.linux.x64)
        }
    }
}

// Android target (D12): B612 ships as an asset from the same file the JVM target bundles
// (fonts/B612-Bold.ttf), so the font is not duplicated in git.
android {
    namespace = "edith.hud"
    compileSdk = 36
    defaultConfig { minSdk = 29 }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    sourceSets["main"].assets.srcDir("src/jvmMain/resources")
}

tasks.withType<Test>().configureEach {
    maxHeapSize = "1g"
    systemProperty("edith.repoRoot", repoRoot.absolutePath)
    systemProperty("java.awt.headless", "true")
    System.getenv("EDITH_REGEN_GOLDENS")?.let { systemProperty("edith.regenGoldens", it) }
    inputs.dir(repoRoot.resolve("schemas/fixtures"))
    inputs.dir(repoRoot.resolve("companion/tests/hud/golden"))
    testLogging {
        events("passed", "failed", "skipped")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}

// `./edith glasses golden` runs `gradle golden`: render every golden state × 2 views, compare
// within tolerance, write the contact sheets (EDITH_REGEN_GOLDENS=1 rewrites the committed set).
val jvmTestTask = tasks.named<Test>("jvmTest")
tasks.register<Test>("golden") {
    group = "verification"
    description = "Render the HUD goldens headless and diff them against the committed set."
    testClassesDirs = jvmTestTask.get().testClassesDirs
    classpath = jvmTestTask.get().classpath
    filter { includeTestsMatching("edith.hud.GoldenTest") }
    systemProperty("edith.goldenOut", repoRoot.resolve("dist").absolutePath)
    outputs.upToDateWhen { false }
}
