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
        versionCode = 12
        versionName = "1.0.11"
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

    // The native side of the answering voice, put next door by mobile/fetch-tts.sh.
    sourceSets.getByName("main") {
        jniLibs.srcDirs("../../libs/jni")
    }
}

// No AndroidX on purpose: a WebView, the platform speech recognizer and the SDK alone build
// the microphone with a screen. The one dependency is the answering voice - sherpa-onnx, a
// jar next door with its arm64 libraries, brought in by mobile/fetch-tts.sh - because the
// phone's own text-to-speech does not sound like a person.
dependencies {
    implementation(files("../../libs/sherpa-onnx.jar"))
}
