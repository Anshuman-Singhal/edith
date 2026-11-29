// :hud-session — everything between raw input, the companion link and the draw pass (S1): the
// session, OkHttp CompanionLink, PTT pre-roll, heading fusion, compositor and provisioning.
// Pure Kotlin/JVM, so the APK (app-android) and the desktop emulator run the same code and the
// emulator's integration test exercises the shipped path (C105, GLS-9).
plugins {
    alias(libs.plugins.kotlin.jvm)
}

val repoRoot = rootDir.parentFile

java { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
kotlin { compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) } }

dependencies {
    api(project(":hud-core"))
    api(project(":platform-api"))
    api(project(":input-fsm"))
    api(libs.okhttp)
    testImplementation(libs.junit)
    testImplementation(libs.okhttp.mockwebserver)
}

tasks.test {
    maxHeapSize = "1g"
    systemProperty("edith.repoRoot", repoRoot.absolutePath)
    testLogging {
        events("passed", "failed", "skipped")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}
