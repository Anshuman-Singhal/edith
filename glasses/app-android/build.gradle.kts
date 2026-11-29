// :app-android — the E.D.I.T.H. HUD app (D12, PLAN §3.8). Flavors: `rayneo` (Mercury SDK host;
// only when the local repo exists, C44) and `generic` (any Android phone; dev and CI).
// Pure-Kotlin logic (InputFsm, PTT pre-roll, heading fusion, compositor, link) lives in
// edith.app.core and is unit-tested on the JVM; Robolectric (sdk 31) covers the activity.
plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

val hasRayneoSdk = rootProject.extra["hasRayneoSdk"] as Boolean
val repoRoot = rootDir.parentFile

android {
    namespace = "edith.app"
    compileSdk = 36
    defaultConfig {
        applicationId = "edith.glasses"
        minSdk = 29
        targetSdk = 34
        versionCode = 1
        versionName = "0.1.0-d12"
        buildConfigField("String", "GIT_REV", "\"${gitRev()}\"")
    }
    buildFeatures { buildConfig = true; compose = true }
    flavorDimensions += "platform"
    productFlavors {
        if (hasRayneoSdk) create("rayneo") { dimension = "platform" }
        create("generic") { dimension = "platform"; applicationIdSuffix = ".generic" }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    packaging {
        resources.excludes += setOf("META-INF/*.kotlin_module", "META-INF/versions/**", "META-INF/INDEX.LIST",
            "META-INF/io.netty.versions.properties", "META-INF/DEPENDENCIES")
    }
    lint { abortOnError = false; checkReleaseBuilds = false }
    testOptions { unitTests { isIncludeAndroidResources = true; all { it.maxHeapSize = "1g" } } }
}

kotlin { compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) } }

fun gitRev(): String = try {
    providers.exec { commandLine("git", "-C", repoRoot.path, "rev-parse", "--short", "HEAD"); isIgnoreExitValue = true }
        .standardOutput.asText.get().trim().ifEmpty { "unknown" }
} catch (_: Exception) { "unknown" }

dependencies {
    implementation(project(":hud-core"))
    implementation(project(":platform-api"))
    implementation(project(":platform-generic"))
    if (hasRayneoSdk) "rayneoImplementation"(project(":platform-rayneo"))
    implementation(libs.okhttp)
    implementation(libs.appcompat)
    implementation(libs.lifecycle.runtime.ktx)
    implementation(libs.coroutines.android)
    testImplementation(libs.junit)
    testImplementation(libs.robolectric)
    testImplementation(libs.androidx.test.core)
    testImplementation(libs.okhttp.mockwebserver)
}

tasks.withType<Test>().configureEach {
    testLogging {
        events("passed", "failed", "skipped")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}
