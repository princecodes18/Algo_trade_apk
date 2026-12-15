plugins {
    id("com.android.application") version "9.3.3" apply false
    id("com.chaquo.python") version "17.2.0" apply false
}

// build.ps1 sends build output outside the repo: a synced folder (OneDrive, Dropbox) would sync and lock it.
allprojects {
    System.getenv("ANDROID_BUILD_DIR")?.let { layout.buildDirectory.set(file("$it/${project.name}")) }
}
