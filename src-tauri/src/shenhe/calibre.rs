use super::types::WorkMesg;
use futures_util::StreamExt;
use once_cell::sync::OnceCell;
use serde::Deserialize;
use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use tauri::{Emitter, Runtime};

pub static CALIBRE_DIR: OnceCell<PathBuf> = OnceCell::new();

#[derive(Deserialize)]
struct GitHubRelease {
    tag_name: String,
    assets: Vec<GitHubAsset>,
}

#[derive(Deserialize)]
struct GitHubAsset {
    name: String,
    browser_download_url: String,
    size: u64,
}

pub fn set_calibre_dir(dir: PathBuf) {
    let _ = CALIBRE_DIR.set(dir);
}

pub fn get_calibre_dir() -> PathBuf {
    if let Some(dir) = CALIBRE_DIR.get() {
        return dir.clone();
    }
    std::env::current_dir()
        .unwrap_or_else(|_| PathBuf::from("."))
        .join("calibre")
}

/// Resolve the path to `ebook-convert`, checking:
/// 1. App-managed Calibre directory (downloaded by this app)
/// 2. Common system installation paths
/// 3. System PATH (`ebook-convert`)
pub fn find_ebook_convert() -> Option<PathBuf> {
    let base = get_calibre_dir();
    let mut candidates: Vec<PathBuf> = Vec::new();

    #[cfg(target_os = "windows")]
    {
        candidates.push(base.join("extracted").join("PFiles64").join("Calibre2").join("ebook-convert.exe"));
        candidates.push(base.join("extracted").join("PFiles").join("Calibre2").join("ebook-convert.exe"));
        candidates.push(base.join("PFiles64").join("Calibre2").join("ebook-convert.exe"));
        candidates.push(base.join("PFiles").join("Calibre2").join("ebook-convert.exe"));
        candidates.push(base.join("Calibre2").join("ebook-convert.exe"));
        candidates.push(base.join("Calibre").join("ebook-convert.exe"));
        candidates.push(base.join("ebook-convert.exe"));
        candidates.push(PathBuf::from(r"C:\Program Files\Calibre2\ebook-convert.exe"));
        candidates.push(PathBuf::from(r"C:\Program Files (x86)\Calibre2\ebook-convert.exe"));
    }

    #[cfg(target_os = "macos")]
    {
        candidates.push(base.join("calibre.app/Contents/MacOS/ebook-convert"));
        candidates.push(PathBuf::from("/Applications/calibre.app/Contents/MacOS/ebook-convert"));
    }

    #[cfg(target_os = "linux")]
    {
        candidates.push(base.join("ebook-convert"));
        candidates.push(base.join("calibre/ebook-convert"));
        candidates.push(PathBuf::from("/usr/bin/ebook-convert"));
        candidates.push(PathBuf::from("/opt/calibre/ebook-convert"));
    }

    for path in candidates {
        if path.is_file() {
            return Some(path);
        }
    }

    // Fallback: check if `ebook-convert` is in PATH
    let mut cmd = Command::new("ebook-convert");
    cmd.arg("--version");
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        use winapi::um::winbase::CREATE_NO_WINDOW;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    if cmd.output().map(|o| o.status.success()).unwrap_or(false) {
        return Some(PathBuf::from("ebook-convert"));
    }

    None
}

fn select_asset(assets: &[GitHubAsset]) -> Result<&GitHubAsset, String> {
    let os = std::env::consts::OS;
    let arch = std::env::consts::ARCH;

    let asset = match (os, arch) {
        ("windows", "aarch64") => assets
            .iter()
            .find(|a| a.name.starts_with("calibre-arm64-") && a.name.ends_with(".msi")),
        ("windows", _) => assets
            .iter()
            .find(|a| a.name.starts_with("calibre-64bit-") && a.name.ends_with(".msi")),
        ("macos", _) => assets
            .iter()
            .find(|a| a.name.starts_with("calibre-") && a.name.ends_with(".dmg")),
        ("linux", "aarch64") => assets
            .iter()
            .find(|a| a.name.starts_with("calibre-") && a.name.ends_with("-arm64.txz")),
        ("linux", "x86_64") => assets
            .iter()
            .find(|a| a.name.starts_with("calibre-") && a.name.ends_with("-x86_64.txz")),
        _ => None,
    };

    asset.ok_or_else(|| format!("No compatible Calibre package found for {os}/{arch}."))
}

fn emit_status<R: Runtime>(window: &tauri::Window<R>, text: &str, progress: f32) {
    let _ = window.emit(
        "event-workmesg",
        WorkMesg::new("text-blue-800 dark:text-blue-300", text),
    );
    let _ = window.emit("event-progress", progress);
}

#[cfg(target_os = "windows")]
fn extract_archive(archive_path: &Path, dest_dir: &Path) -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    use winapi::um::winbase::CREATE_NO_WINDOW;

    // msiexec /a copies the MSI itself into TARGETDIR, so TARGETDIR must be a separate directory
    let target_dir = dest_dir.join("extracted");
    fs::create_dir_all(&target_dir).map_err(|e| format!("Failed to create target dir: {e}"))?;

    let status = Command::new("msiexec")
        .args([
            "/a",
            archive_path.to_str().unwrap_or_default(),
            "/qn",
            &format!("TARGETDIR={}", target_dir.to_str().unwrap_or_default()),
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .status()
        .map_err(|e| format!("Failed to run msiexec: {e}"))?;

    if !status.success() {
        return Err(format!("msiexec failed with exit code {:?}", status.code()));
    }

    // Remove the redundant MSI copy created by msiexec /a inside TARGETDIR
    if let Some(fname) = archive_path.file_name() {
        let _ = fs::remove_file(target_dir.join(fname));
    }
    Ok(())
}

#[cfg(target_os = "macos")]
fn extract_archive(archive_path: &Path, dest_dir: &Path) -> Result<(), String> {
    let mount_point = dest_dir.join("_dmg_mount");
    fs::create_dir_all(&mount_point).map_err(|e| e.to_string())?;

    let attach = Command::new("hdiutil")
        .args([
            "attach",
            "-nobrowse",
            "-quiet",
            "-mountpoint",
            mount_point.to_str().unwrap_or_default(),
            archive_path.to_str().unwrap_or_default(),
        ])
        .status()
        .map_err(|e| format!("hdiutil attach failed: {e}"))?;
    if !attach.success() {
        return Err("Failed to mount Calibre DMG.".to_string());
    }

    let app_src = mount_point.join("calibre.app");
    let app_dst = dest_dir.join("calibre.app");
    if app_dst.exists() {
        let _ = fs::remove_dir_all(&app_dst);
    }

    let cp_res = Command::new("cp")
        .args([
            "-R",
            app_src.to_str().unwrap_or_default(),
            app_dst.to_str().unwrap_or_default(),
        ])
        .status()
        .map_err(|e| format!("cp calibre.app failed: {e}"));

    let _ = Command::new("hdiutil")
        .args(["detach", "-quiet", mount_point.to_str().unwrap_or_default()])
        .status();
    let _ = fs::remove_dir_all(&mount_point);

    let cp_status = cp_res?;
    if !cp_status.success() {
        return Err("Failed to copy calibre.app from DMG.".to_string());
    }
    Ok(())
}

#[cfg(target_os = "linux")]
fn extract_archive(archive_path: &Path, dest_dir: &Path) -> Result<(), String> {
    let status = Command::new("tar")
        .args([
            "-xJf",
            archive_path.to_str().unwrap_or_default(),
            "-C",
            dest_dir.to_str().unwrap_or_default(),
        ])
        .status()
        .map_err(|e| format!("tar extract failed: {e}"))?;
    if !status.success() {
        return Err("Failed to extract Calibre tar.xz archive.".to_string());
    }
    Ok(())
}

pub async fn download_and_install_calibre<R: Runtime>(
    window: &tauri::Window<R>,
) -> Result<String, String> {
    emit_status(window, "Fetching latest Calibre release info...", 2.0);

    let client = reqwest::Client::builder()
        .user_agent("ebook-wordwise")
        .build()
        .map_err(|e| format!("HTTP client error: {e}"))?;

    let release: GitHubRelease = client
        .get("https://api.github.com/repos/kovidgoyal/calibre/releases/latest")
        .send()
        .await
        .map_err(|e| format!("Failed to fetch Calibre release: {e}"))?
        .error_for_status()
        .map_err(|e| format!("GitHub API error: {e}"))?
        .json()
        .await
        .map_err(|e| format!("Failed to parse release JSON: {e}"))?;

    let asset = select_asset(&release.assets)?;
    let calibre_dir = get_calibre_dir();
    fs::create_dir_all(&calibre_dir).map_err(|e| format!("Failed to create dir: {e}"))?;

    let archive_path = calibre_dir.join(&asset.name);
    let total_size = asset.size.max(1);
    let total_mb = total_size as f64 / (1024.0 * 1024.0);

    emit_status(
        window,
        &format!("Downloading Calibre {} ({:.0} MB)...", release.tag_name, total_mb),
        5.0,
    );

    let resp = client
        .get(&asset.browser_download_url)
        .send()
        .await
        .map_err(|e| format!("Download failed: {e}"))?
        .error_for_status()
        .map_err(|e| format!("Download HTTP error: {e}"))?;

    let mut file = File::create(&archive_path).map_err(|e| format!("Create file failed: {e}"))?;
    let mut downloaded: u64 = 0;
    let mut last_percent: i32 = 5;
    let mut stream = resp.bytes_stream();

    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|e| format!("Download stream error: {e}"))?;
        file.write_all(&chunk).map_err(|e| format!("Write error: {e}"))?;
        downloaded += chunk.len() as u64;
        let pct = 5 + ((downloaded as f64 / total_size as f64) * 80.0) as i32;
        if pct > last_percent {
            last_percent = pct;
            let dl_mb = downloaded as f64 / (1024.0 * 1024.0);
            emit_status(
                window,
                &format!(
                    "Downloading Calibre {} ({:.1} / {:.0} MB)...",
                    release.tag_name, dl_mb, total_mb
                ),
                pct as f32,
            );
        }
    }
    drop(file);

    emit_status(window, "Extracting Calibre (this may take a moment)...", 88.0);
    let archive_clone = archive_path.clone();
    let dir_clone = calibre_dir.clone();
    tauri::async_runtime::spawn_blocking(move || extract_archive(&archive_clone, &dir_clone))
        .await
        .map_err(|e| format!("Extract task panicked: {e}"))??;

    let _ = fs::remove_file(&archive_path);

    if find_ebook_convert().is_some() {
        let _ = window.emit("event-progress", 100.0);
        Ok(format!(
            "Calibre {} installed successfully, you're good to go!",
            release.tag_name
        ))
    } else {
        Err("Calibre extracted, but ebook-convert binary was not found.".to_string())
    }
}
