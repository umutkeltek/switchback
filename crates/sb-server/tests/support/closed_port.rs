//! An address that refuses connections for as long as this value lives. The
//! port stays bound without listening, so the system gives it to nobody else.
//! A port that was let go can be the next fake server of another test.

pub struct ClosedPort {
    _bound: tokio::net::TcpSocket,
    pub addr: std::net::SocketAddr,
}

impl ClosedPort {
    pub fn new() -> Self {
        let bound = tokio::net::TcpSocket::new_v4().unwrap();
        bound.bind("127.0.0.1:0".parse().unwrap()).unwrap();
        let addr = bound.local_addr().unwrap();
        Self {
            _bound: bound,
            addr,
        }
    }
}
