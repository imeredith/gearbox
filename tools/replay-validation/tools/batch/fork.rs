
// Appended by tmtasengine.batch to the single-file adapter, whose `main` becomes `run`.

/// Load the packs once, then give each path on stdin its own fork of that state. A replay only
/// ever changes its copy, and an abort, panic or stack overflow ends only its own process.
fn main() -> Result<()> {
    use std::io::{self, BufRead, Read, Seek};
    use std::os::{fd::AsRawFd, unix::ffi::OsStringExt, unix::process::ExitStatusExt};

    let dir = env::args_os().nth(1).context("expected Packs directory")?;
    let packs = PackSet::open(Path::new(&dir)).context("open game packs");
    if let Ok(packs) = &packs {
        // Fills the process-wide block catalog. On failure each replay retries and reports it.
        let _ = gearbox_packs::assets::Assets::from_packs(packs, &gearbox_packs::catalog::PAKS);
    }
    for path in io::stdin().lock().split(b'\n') {
        let path = std::ffi::OsString::from_vec(path?);
        let (mut out, mut err) = (capture()?, capture()?);
        // Forking is sound here because this process never starts a thread.
        let pid = unsafe { libc::fork() };
        ensure!(pid >= 0, "fork: {}", io::Error::last_os_error());
        if pid == 0 {
            for (file, fd) in [(&out, 1), (&err, 2)] {
                let copied = unsafe { libc::dup2(file.as_raw_fd(), fd) };
                ensure!(copied == fd, "redirect output: {}", io::Error::last_os_error());
            }
            // Returning from main reports an error exactly as the single-file adapter does.
            return run(path, packs);
        }
        let mut status = 0;
        let waited = unsafe { libc::waitpid(pid, &mut status, 0) };
        ensure!(waited == pid, "wait: {}", io::Error::last_os_error());
        let status = std::process::ExitStatus::from_raw(status);
        let text = |file: &mut fs::File| -> Result<String> {
            let mut bytes = Vec::new();
            file.rewind()?;
            file.read_to_end(&mut bytes)?;
            Ok(String::from_utf8_lossy(&bytes).into_owned())
        };
        println!(
            "{}",
            json!({
                "code": status.code().or(status.signal().map(|signal| -signal)),
                "stdout": text(&mut out)?, "stderr": text(&mut err)?
            })
        );
    }
    Ok(())
}

/// A pipe could fill and block the replay while the parent waits for it to exit.
fn capture() -> Result<fs::File> {
    use std::os::fd::FromRawFd;
    let fd = unsafe { libc::memfd_create(c"replay".as_ptr(), libc::MFD_CLOEXEC) };
    ensure!(fd >= 0, "capture output: {}", std::io::Error::last_os_error());
    Ok(unsafe { fs::File::from_raw_fd(fd) })
}
