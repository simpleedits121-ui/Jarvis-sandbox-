plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "com.jarvis.sandbox"
    compileSdk = 36
    ndkVersion = "27.2.12479018"

    defaultConfig {
        applicationId = "com.jarvis.sandbox"
        minSdk = 26
        targetSdk = 35
        versionCode = 7
        versionName = "0.6.3"
        ndk { abiFilters += listOf("arm64-v8a") }
        externalNativeBuild {
            cmake { cppFlags += listOf("-O3", "-std=c++17") }
        }
    }

    // A new install ID avoids colliding with earlier spatial preview APKs
    // that were signed by ephemeral GitHub runner debug keys.
    // Subsequent CI builds keep this ID and use the stable debug keystore below.
    signingConfigs {
        create("spatialDebug") {
            storeFile = rootProject.file("ci/jarvis-debug.keystore")
            storePassword = "jarvisdebug"
            keyAlias = "jarvisdebug"
            keyPassword = "jarvisdebug"
        }
    }

    buildTypes {
        getByName("debug") {
            applicationIdSuffix = ".spatial2"
            versionNameSuffix = "-spatial"
            val stableDebugKey = rootProject.file("ci/jarvis-debug.keystore")
            if (stableDebugKey.exists()) {
                signingConfig = signingConfigs.getByName("spatialDebug")
            }
        }
    }

    externalNativeBuild {
        cmake { path = file("src/main/cpp/CMakeLists.txt"); version = "3.22.1" }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
    }
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2025.06.01"))
    implementation("androidx.activity:activity-compose:1.10.1")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.media3:media3-exoplayer:1.7.1")
    implementation("io.github.sceneview:arsceneview:4.18.0")
    implementation("com.google.mediapipe:tasks-vision:0.10.21")
    debugImplementation("androidx.compose.ui:ui-tooling")
}
