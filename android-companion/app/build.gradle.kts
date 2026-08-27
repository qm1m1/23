plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.uavinsight.companion"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.uavinsight.companion"
        minSdk = 26
        targetSdk = 35
        versionCode = 9
        versionName = "0.6.0-bound-workstation"
        ndk { abiFilters += "arm64-v8a" }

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
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
}
