plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

android {
    namespace = "com.algotrading.phone"
    compileSdk = 36
    defaultConfig {
        applicationId = "com.algotrading.phone"
        minSdk = 24
        targetSdk = 36
        versionCode = 1
        versionName = "1.0"
        ndk {
            // phones are arm64-v8a; x86_64 is only for the emulator (build.ps1 -Emulator)
            abiFilters += providers.gradleProperty("abis").getOrElse("arm64-v8a").split(",")
        }
    }
    buildTypes {
        // release = not debuggable, so USB debugging cannot read the saved token.
        // Signed with this PC's debug key: enough for installing by hand, not for a store.
        getByName("release") {
            signingConfig = signingConfigs.getByName("debug")
        }
    }
}

// The Flask app and the two skill files it imports. Nothing else: no .env, no data/.
val repo = rootDir.parentFile
val stagePython = tasks.register<Sync>("stagePython") {
    from(repo) {
        include("app/**")
        exclude("**/__pycache__/**")
    }
    from(repo.resolve(".claude/skills/ict-smc-algo/scripts")) {
        include("ict_primitives.py", "example_strategy.py")
    }
    into(layout.buildDirectory.dir("stagedPython"))
}
tasks.matching { it.name.startsWith("merge") && it.name.endsWith("PythonSources") }
    .configureEach { dependsOn(stagePython) }

chaquopy {
    defaultConfig {
        version = "3.12"
        System.getenv("CHAQUOPY_PYTHON")?.let { buildPython(it) }
        pip {
            install("-r", "../requirements.txt")
        }
        extractPackages("app") // Flask reads templates and static files as real files
    }
    sourceSets {
        getByName("main") {
            srcDir(layout.buildDirectory.dir("stagedPython").get().asFile)
        }
    }
}
