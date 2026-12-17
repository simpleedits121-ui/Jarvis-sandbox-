plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "com.jarvis.sandbox"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.jarvis.sandbox"
        minSdk = 26
        targetSdk = 35
        versionCode = 6
        versionName = "0.6.1"
    }

    // Keep CI/debug builds installable beside the user's existing JARVIS app.
    // This avoids destructive uninstall steps while the debug signing key changes per runner.
    buildTypes {
        getByName("debug") {
            applicationIdSuffix = ".spatial"
            versionNameSuffix = "-spatial"
        }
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
    implementation("io.github.sceneview:arsceneview:4.18.0")
    implementation("com.google.mediapipe:tasks-vision:0.10.21")
    debugImplementation("androidx.compose.ui:ui-tooling")
}
