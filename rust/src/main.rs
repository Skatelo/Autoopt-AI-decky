//! Looks through all processes for AutoOpt while a game runs. Python needs over 10 ms of processor time for that, every few
//! seconds, on a processor the game wants for itself.
//!
//! One question per line comes in, one line goes out. It ends when the plugin closes the pipe. It only reads, needs no
//! rights of its own, and `py_modules/autoopt/detector.py` does the same in Python where this program cannot run.
//!
//!     games                 ids of the running games, separated by spaces
//!     generator <id>        who generates frames inside this game, or an empty line
//!     counter               is this Game Mode (0 or 1), ids of the FPS counter's processes, its settings file; separated by tabs
//!     wine <server folder>  is a Wine server at work there (0 or 1)
#![forbid(unsafe_code)]

use std::collections::BTreeSet;
use std::fs::{self, File};
use std::io::{self, BufRead, ErrorKind, Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};

/// Threads that AMD's and Intel's libraries start for frame generation. Linux keeps 15 letters. The same as in detector.py.
const GENERATORS: [(&[u8], &str); 3] = [(b"AMD FSR Interpo", "FSR"), (b"AMD ML Interpol", "FSR"), (b"XeSS-FG Present", "XeSS")];

/// Reads a file into `into`. False, and nothing in it, if that is not possible: the process ended, or is someone else's.
///
/// `read_to_end` asks for the size and for more several times. Linux fills the buffer if there is enough, so a part of it is the end.
fn read(path: &Path, into: &mut Vec<u8>) -> bool {
    into.resize(into.capacity().max(1 << 14), 0);
    let mut filled = 0;
    let done = File::open(path).and_then(|mut file| loop {
        match file.read(&mut into[filled..])? {
            more if filled + more < into.len() => {
                filled += more;
                return Ok(());
            }
            more => filled += more,
        }
        into.resize(2 * filled, 0);
    });
    into.truncate(if done.is_ok() { filled } else { 0 });
    done.is_ok()
}

/// The folders of all processes.
fn processes(proc: &Path) -> impl Iterator<Item = PathBuf> {
    fs::read_dir(proc).into_iter().flatten().flatten().filter_map(|entry| {
        let name = entry.file_name();
        name.as_bytes().iter().all(u8::is_ascii_digit).then(|| entry.path())
    })
}

fn parts(data: &[u8]) -> impl Iterator<Item = &[u8]> {
    data.split(|&byte| byte == 0)
}

/// Steam starts every game through `reaper SteamLaunch AppId=<id>`.
fn games(proc: &Path) -> String {
    let (mut found, mut data) = (BTreeSet::new(), Vec::new());
    for process in processes(proc) {
        if read(&process.join("cmdline"), &mut data) && parts(&data).any(|part| part == b"SteamLaunch") {
            let ids = parts(&data).filter_map(|part| part.strip_prefix(b"AppId="));
            found.extend(ids.filter(|id| id.iter().all(u8::is_ascii_digit)).map(text));
        }
    }
    Vec::from_iter(found).join(" ")
}

fn generator(proc: &Path, appid: &str) -> String {
    let wanted = [format!("SteamAppId={appid}"), format!("SteamGameId={appid}")];
    let mut data = Vec::new();
    for process in processes(proc) {
        read(&process.join("environ"), &mut data);
        if !parts(&data).any(|part| wanted.iter().any(|one| one.as_bytes() == part)) {
            continue;
        }
        for thread in fs::read_dir(process.join("task")).into_iter().flatten().flatten() {
            read(&thread.path().join("comm"), &mut data);
            if let Some((_, name)) = GENERATORS.iter().find(|(comm, _)| *comm == data.trim_ascii()) {
                return name.to_string();
            }
        }
    }
    String::new()
}

fn counter(proc: &Path) -> String {
    let (mut game_mode, mut ids, mut settings, mut data) = (false, Vec::new(), String::new(), Vec::new());
    for process in processes(proc) {
        read(&process.join("comm"), &mut data);
        let name = data.trim_ascii();
        game_mode |= name.starts_with(b"gamescope");
        // An empty command line: it crashed and is only still listed.
        if name == b"mangoapp" && read(&process.join("cmdline"), &mut data) && !data.is_empty() {
            ids.extend(process.file_name().map(|id| id.to_string_lossy().into_owned()));
            read(&process.join("environ"), &mut data);
            settings = parts(&data).find_map(|part| part.strip_prefix(b"MANGOHUD_CONFIGFILE=")).map(text).unwrap_or_default();
        }
    }
    format!("{}\t{}\t{}", u8::from(game_mode), ids.join(" "), settings)
}

/// Every Wine server works in a folder named after the device and inode of its Windows folder.
fn wine(proc: &Path, folder: &str) -> String {
    let mut data = Vec::new();
    let found = processes(proc).any(|process| {
        read(&process.join("comm"), &mut data)
            && data.starts_with(b"wineserver")
            && match fs::read_link(process.join("cwd")) {
                Ok(place) => place.file_name().is_some_and(|name| name.as_bytes() == folder.as_bytes()),
                Err(error) => error.kind() == ErrorKind::PermissionDenied, // a Wine server that hides what it serves
            }
    });
    u8::from(found).to_string()
}

/// For one line of an answer.
fn text(data: &[u8]) -> String {
    String::from_utf8_lossy(data).replace(['\n', '\t'], " ")
}

fn answer(proc: &Path, question: &str) -> String {
    match question.split_once(' ').unwrap_or((question, "")) {
        ("games", "") => games(proc),
        ("generator", appid) => generator(proc, appid),
        ("counter", "") => counter(proc),
        ("wine", folder) => wine(proc, folder),
        _ => "?".into(),
    }
}

fn main() -> io::Result<()> {
    let proc = PathBuf::from(std::env::args_os().nth(1).unwrap_or_else(|| "/proc".into()));
    let mut out = io::stdout().lock();
    for question in io::stdin().lock().lines() {
        out.write_all(format!("{}\n", answer(&proc, &question?)).as_bytes())?;
        out.flush()?;
    }
    Ok(())
}
