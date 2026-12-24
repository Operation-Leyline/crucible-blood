//! Starts the service the environment names, for Rust tests that the end-to-end runner points at
//! a server of another runtime. Each test has a server of its own, as it does in process.
#![allow(dead_code)]

use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::process::{Command, Stdio};

/// Serves `name` with the program in `E2E_SERVER`, and returns its address. The runner ends the
/// whole process group, and with it every server a test left running.
pub fn address(name: &str) -> String {
    let program = std::env::var("E2E_SERVER").expect("E2E_SERVER names the server to test");
    let mut child = Command::new(program)
        .arg(name)
        .stdout(Stdio::piped())
        .spawn()
        .expect("the server starts");
    let mut line = String::new();
    BufReader::new(child.stdout.take().expect("piped"))
        .read_line(&mut line)
        .expect("the server says where it listens");
    // The runner counts these, so that a run which started no server cannot pass.
    let mut started = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(std::env::var("E2E_STARTED").expect("E2E_STARTED"))
        .expect("the record of servers");
    started
        .write_all(format!("{name} {}\n", child.id()).as_bytes())
        .expect("the record of servers");
    line.trim()
        .strip_prefix("listening on ")
        .unwrap_or_else(|| panic!("the server said {line:?}"))
        .to_owned()
}

pub fn endpoint(name: &str) -> String {
    format!("http://{}", address(name))
}

/// One plain request, answered with the body: for what a service tells its tests about itself.
pub fn call(address: &str, method: &str, path: &str, body: &str) -> String {
    let mut stream = TcpStream::connect(address).expect("connect");
    let request = format!(
        "{method} {path} HTTP/1.1\r\nhost: {address}\r\nconnection: close\r\ncontent-length: {}\r\n\r\n{body}",
        body.len()
    );
    stream.write_all(request.as_bytes()).expect("send");
    let mut answer = String::new();
    stream.read_to_string(&mut answer).expect("answer");
    answer
        .split_once("\r\n\r\n")
        .map(|(_, body)| body.to_owned())
        .unwrap_or_default()
}
