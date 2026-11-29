// WS-H hud-core (D11): protocol models, WS client, layout math, HudRenderer, Glyphs, B612, lints.
// PLAN §3.7–§3.8, docs/spec/hud.md. KMP commonMain + jvm; D12 adds the android target.
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.kotlin.multiplatform)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

// Pinned per PLAN §4.2 (Compose Multiplatform 1.9.3, skiko 0.9.22.2, Ktor 3.3.3). Catalog entries
// requested from WS-G in docs/requests/h.md; until then the pins live here.
val composeVersion = "1.9.3"
val skikoVersion = "0.9.22.2"
val ktorVersion = "3.3.3"
val repoRoot = rootDir.parentFile

kotlin {
    jvm { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }
    sourceSets {
        commonMain.dependencies {
            api("org.jetbrains.compose.runtime:runtime:$composeVersion")
            api("org.jetbrains.compose.ui:ui:$composeVersion")
            api("org.jetbrains.compose.foundation:foundation:$composeVersion")
            api(libs.serialization.json)
            api(libs.coroutines.core)
            api("io.ktor:ktor-client-core:$ktorVersion")
            api("io.ktor:ktor-client-websockets:$ktorVersion")
        }
        jvmMain.dependencies {
            api("io.ktor:ktor-client-okhttp:$ktorVersion")
        }
        jvmTest.dependencies {
            implementation(kotlin("test-junit"))
            implementation(libs.junit)
            runtimeOnly("org.jetbrains.skiko:skiko-awt-runtime-linux-x64:$skikoVersion")
        }
    }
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
