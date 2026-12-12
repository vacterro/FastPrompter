//! Diagnostic probe: dump Rust's Unicode word/lower tables so the Python
//! differential harness can compare them with the active interpreter.
//!
//! Not part of the shipped extension; `cargo run --example unicode_probe`.

fn main() {
    println!("rustc={}", rustc_version());
    // Word ranges: Rust `char::is_alphanumeric()` (the pre-compat rule).
    let mut start: Option<u32> = None;
    let mut previous: u32 = 0;
    for code in 0u32..=0x10FFFF {
        let Some(ch) = char::from_u32(code) else {
            continue;
        };
        let word = ch.is_alphanumeric() || ch == '_';
        match (word, start) {
            (true, None) => start = Some(code),
            (false, Some(begin)) => {
                println!("W {:X} {:X}", begin, previous);
                start = None;
            }
            _ => {}
        }
        previous = code;
    }
    if let Some(begin) = start {
        println!("W {:X} {:X}", begin, 0x10FFFF);
    }
    // Lowercase: every scalar whose Rust lower mapping is not itself.
    for code in 0u32..=0x10FFFF {
        let Some(ch) = char::from_u32(code) else {
            continue;
        };
        let lowered: String = ch.to_lowercase().collect();
        if lowered != ch.to_string() {
            let mapped: Vec<String> = lowered.chars().map(|c| format!("{:X}", c as u32)).collect();
            println!("L {:X} {}", code, mapped.join(","));
        }
    }
}

fn rustc_version() -> &'static str {
    option_env!("RUSTC_VERSION").unwrap_or("unknown")
}
