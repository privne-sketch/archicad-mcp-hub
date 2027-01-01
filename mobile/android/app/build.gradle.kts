plugins {
    id("com.android.application")
}

android {
    namespace = "io.github.privne.archicadhub"
    compileSdk = 35

    defaultConfig {
        applicationId = "io.github.privne.archicadhub"
        minSdk = 24
        targetSdk = 35
        versionCode = 3
        versionName = "1.0.2"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

// No dependencies on purpose: a WebView, the platform speech recognizer and the platform
// text-to-speech are enough for a microphone with a screen. That also keeps the build free of
// AndroidX, so the project compiles with the SDK alone.
dependencies {
}
