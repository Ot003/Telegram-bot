plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// CI signs with a fixed key when the ANDROID_KEYSTORE_* secrets are set, so updates install over the
// old app. Without them it falls back to a throwaway debug key (uninstall before installing a new build).
val ksFile = System.getenv("ANDROID_KEYSTORE_FILE")

android {
    namespace = "com.onntyme.zerozerothree"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.onntyme.zerozerothree"
        minSdk = 26
        targetSdk = 35
        versionCode = (System.getenv("GITHUB_RUN_NUMBER") ?: "1").toInt()
        versionName = "1.0." + (System.getenv("GITHUB_RUN_NUMBER") ?: "0")
    }

    signingConfigs {
        if (!ksFile.isNullOrBlank()) {
            create("release") {
                storeFile = file(ksFile)
                storePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("ANDROID_KEY_ALIAS")
                keyPassword = System.getenv("ANDROID_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = if (!ksFile.isNullOrBlank()) signingConfigs.getByName("release")
                            else signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    // the speech model is already compressed; storing it as-is keeps installs fast
    androidResources {
        noCompress += listOf("mdl", "fst", "int", "conf", "mat", "txt")
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    // Offline wake-word listening ("003"): runs on the phone, nothing leaves it until you're heard.
    implementation("com.alphacephei:vosk-android:0.3.47")
    implementation("net.java.dev.jna:jna:5.13.0@aar")
}
