//! The runner service of another process, seen as the channel tests see their own: its hub, its
//! connections and its pusher answer over HTTP.

use crucible_server_runtime_rust::channels::SendError;
use weather_service::runner::RunnerEvent as ServerEvent;

struct Server {
    address: std::net::SocketAddr,
    hub: RemoteHub,
    service: RemoteService,
}

async fn serve() -> Server {
    let address: std::net::SocketAddr = live::address("runner").parse().unwrap();
    Server {
        address,
        hub: RemoteHub(address),
        service: RemoteService(address),
    }
}

fn ask(address: std::net::SocketAddr, path: &str, body: &str) -> String {
    live::call(&address.to_string(), "POST", path, body)
}

fn lines(text: &str) -> Vec<String> {
    text.lines().map(str::to_owned).collect()
}

struct RemoteHub(std::net::SocketAddr);

impl RemoteHub {
    fn log(&self) -> Vec<String> {
        lines(&ask(self.0, "/hub/log", ""))
    }

    fn open_ids(&self) -> Vec<String> {
        lines(&ask(self.0, "/hub/open", ""))
    }
}

struct RemoteService(std::net::SocketAddr);

impl RemoteService {
    /// One entry for each socket the host holds.
    fn connections(&self) -> Vec<()> {
        vec![(); ask(self.0, "/hub/connections", "").parse().unwrap()]
    }

    fn pusher(&self) -> std::net::SocketAddr {
        self.0
    }
}

struct RunnerChannelSender(std::net::SocketAddr);

impl RunnerChannelSender {
    fn new(pusher: std::net::SocketAddr) -> Self {
        Self(pusher)
    }

    async fn send(&self, id: &str, event: &ServerEvent) -> Result<(), SendError> {
        let ServerEvent::Offer(text) = event else {
            panic!("the tests push offers")
        };
        match ask(self.0, &format!("/hub/offer/{id}"), text).as_str() {
            "sent" => Ok(()),
            "closed" => Err(SendError::Closed),
            other => panic!("the push failed: {other}"),
        }
    }
}
