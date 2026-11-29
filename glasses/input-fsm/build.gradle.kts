// :input-fsm — the raw-event input state machine (C46, C47, C101, C106; hud.md §7) and the
// `input.event` wire model. Pure Kotlin/JVM with no hud-core or Android dependency, so the HUD
// (via :hud-session) and the selftest (T6/T7 replay, GLS-11; C74) run the same classifier.
plugins {
    alias(libs.plugins.kotlin.jvm)
    alias(libs.plugins.kotlin.serialization)
}

java { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
kotlin { compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) } }

dependencies {
    api(libs.serialization.json)
    testImplementation(libs.junit)
}

tasks.test {
    maxHeapSize = "512m"
    testLogging {
        events("passed", "failed", "skipped")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}
