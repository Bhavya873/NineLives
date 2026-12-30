//! The server's settings, read from environment variables. Each error says which
//! variable to fix, and never shows the token.

use std::path::PathBuf;

/// The shortest `MOMENTS_TOKEN` the server starts with, in characters.
pub const MIN_TOKEN_CHARS: usize = 32;
/// `PORT` when unset.
pub const DEFAULT_PORT: u16 = 8090;
/// `MOMENTS_MAX` when unset: at 1 KB a moment, at most about 10 MB.
pub const DEFAULT_MAX_MOMENTS: usize = 10_000;

/// What the server is run with.
pub struct Settings {
    /// `PORT`: the TCP port to listen on.
    pub port: u16,
    /// `MOMENTS_FILE`: the JSON Lines file, on a volume.
    pub file: PathBuf,
    /// `MOMENTS_MAX`: the most moments the file may hold.
    pub max_moments: usize,
    /// `MOMENTS_TOKEN`: what the owner sends to download the moments.
    pub token: String,
}

/// A variable that is missing or wrong.
#[derive(Debug, thiserror::Error)]
#[error("{name} {problem}")]
pub struct SettingsError {
    name: &'static str,
    problem: String,
}

impl Settings {
    /// Reads the settings through `var`, which gives a variable's value if it is set.
    pub fn read(var: impl Fn(&str) -> Option<String>) -> Result<Settings, SettingsError> {
        let token = var("MOMENTS_TOKEN").ok_or_else(|| {
            let problem = format!("is not set; use at least {MIN_TOKEN_CHARS} random characters");
            bad("MOMENTS_TOKEN", problem)
        })?;
        if token.len() < MIN_TOKEN_CHARS || !token.bytes().all(|byte| byte.is_ascii_graphic()) {
            let problem =
                format!("must be at least {MIN_TOKEN_CHARS} ASCII characters with no spaces");
            return Err(bad("MOMENTS_TOKEN", problem));
        }
        let file = var("MOMENTS_FILE").filter(|path| !path.is_empty());
        let file = file.ok_or_else(|| {
            bad(
                "MOMENTS_FILE",
                "is not set; give a file path on a volume".into(),
            )
        })?;
        Ok(Settings {
            port: number(&var, "PORT", DEFAULT_PORT)?,
            file: PathBuf::from(file),
            max_moments: number(&var, "MOMENTS_MAX", DEFAULT_MAX_MOMENTS)?,
            token,
        })
    }
}

/// The number in variable `name`, or `default` if it is unset.
fn number<T: std::str::FromStr>(
    var: &impl Fn(&str) -> Option<String>,
    name: &'static str,
    default: T,
) -> Result<T, SettingsError> {
    match var(name) {
        None => Ok(default),
        Some(text) => text
            .parse()
            .map_err(|_| bad(name, format!("is \"{text}\"; give a whole number"))),
    }
}

fn bad(name: &'static str, problem: String) -> SettingsError {
    SettingsError { name, problem }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOKEN: &str = "0123456789abcdef0123456789abcdef";

    fn read(pairs: &[(&str, &str)]) -> Result<Settings, String> {
        Settings::read(|name| {
            let found = pairs.iter().find(|(key, _)| *key == name);
            found.map(|(_, value)| value.to_string())
        })
        .map_err(|error| error.to_string())
    }

    #[test]
    fn a_token_and_a_file_are_enough() {
        let settings = read(&[("MOMENTS_TOKEN", TOKEN), ("MOMENTS_FILE", "/data/m")]).unwrap();

        assert_eq!(settings.port, DEFAULT_PORT);
        assert_eq!(settings.max_moments, DEFAULT_MAX_MOMENTS);
    }

    #[test]
    fn a_missing_or_short_token_is_refused_without_showing_it() {
        let short = &TOKEN[1..];
        for pairs in [vec![], vec![("MOMENTS_TOKEN", short)]] {
            let message = read(&pairs).err().unwrap();

            assert!(message.starts_with("MOMENTS_TOKEN"), "{message}");
            assert!(!message.contains(short), "{message}");
        }
    }

    #[test]
    fn a_missing_file_or_a_bad_number_is_named() {
        let no_file = read(&[("MOMENTS_TOKEN", TOKEN)]).err().unwrap();
        let bad_max = read(&[
            ("MOMENTS_TOKEN", TOKEN),
            ("MOMENTS_FILE", "m"),
            ("MOMENTS_MAX", "lots"),
        ]);

        assert!(no_file.starts_with("MOMENTS_FILE"), "{no_file}");
        assert!(bad_max.err().unwrap().starts_with("MOMENTS_MAX"));
    }
}
