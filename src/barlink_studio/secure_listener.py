"""Loopback TLS with an optional supervised, exact-source TCP listener."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Thread
from uuid import uuid4
import ipaddress
import socket
import ssl

from .https_entry import Entry


def office_plan(address, network, port, external):
    """Address planning alone never enables an external socket."""
    ip = ipaddress.IPv4Address(address)
    net = ipaddress.IPv4Network(network)
    if (not ip.is_private or not net.is_private or ip.is_loopback or ip.is_multicast
            or ip.is_link_local or ip.is_unspecified or ip not in net
            or ip in (net.network_address, net.broadcast_address)
            or not all(type(n) is int and 1024 <= n <= 65535 for n in (port, external))
            or port == external):
        raise ValueError("地址、客户端网段或端口不符合要求")
    return dict(front=(address, external), upstream=("127.0.0.1", port),
                origin=f"https://{address}:{external}", network=network, transport="tcp", tls="V2", enabled=False)


class _Upstream:
    """Pin a live client socket before dial. A local direct dial cannot enter the handler."""
    def __init__(self, address):
        from threading import Lock
        self.address, self.active, self.lock = address, {}, Lock()

    @contextmanager
    def dial(self, address, *, timeout):
        if address != self.address:
            raise ValueError("上游变更")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.settimeout(timeout)
            sock.bind(("127.0.0.1", 0))
            source = sock.getsockname()
            with self.lock:
                if source in self.active:
                    raise ValueError("重复连接")
                self.active[source] = sock
            try:
                sock.connect(address)
                yield sock
            finally:
                with self.lock:
                    del self.active[source]

    def paired(self, addr, request):
        try:
            with self.lock:
                other = self.active.get(addr)
                return (other is not None and request.getpeername() == addr == other.getsockname()
                        and request.getsockname() == self.address == other.getpeername())
        except OSError:
            return False


@contextmanager
def listen(context, factory, lane, tick, *, office=None, rehearse=False, access=None, admitted=None):
    if not isinstance(context, ssl.SSLContext) or context.protocol != ssl.PROTOCOL_TLS_SERVER:
        raise ValueError("缺少 HTTPS 配置")
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_alpn_protocols(["http/1.1"])
    slots = BoundedSemaphore(8)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def handle_expect_100(self):
            self.send_error(417)
            return False

        def send_response(self, code, *args):
            self.status = code
            return super().send_response(code, *args)

        def serve(self):
            if not hasattr(self, "channel"):
                self.channel = str(uuid4())
            self.status = 0
            self.delivery_ids = None
            try:
                if lane.stopping.is_set() or not lane.valid():
                    self.close_connection = True
                    self.send_error(503)
                    return
                if office is not None and (guard() is not True or
                        not self.server.pairs.paired(self.client_address, self.connection)):
                    self.close_connection = True
                    self.send_error(503)
                    return
                entry.handle(self)
            finally:
                tick("http", tls=self.channel, protocol=self.connection.version(),
                     delivery=self.delivery_ids if self.status==200 else None,
                     status=self.status, method=self.command, port=self.client_address[1],
                     path=self.path if self.status == 200 else None,
                     host=self.headers.get("Host") == origin[8:],
                     origin=self.headers.get("Origin") == origin,
                     csrf=bool(self.headers.get("X-CSRF-Token")))
        do_PATCH = do_POST = do_PUT = do_GET = serve

    class Local(ThreadingHTTPServer):
        daemon_threads = False
        allow_reuse_address = False

        def server_bind(self):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

        def process_request(self, request, address):
            if not slots.acquire(False):
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, address)
            except BaseException:
                slots.release()
                raise

        def process_request_thread(self, request, address):
            from threading import current_thread
            current_thread().name = "studio-client"
            try:
                super().process_request_thread(request, address)
            finally:
                slots.release()

        def handle_error(self, *args):
            import sys
            tick("client_error", kind=sys.exc_info()[0].__name__)

        def finish_request(self, sock, addr):
            sock.settimeout(6)
            with context.wrap_socket(sock, server_side=True) as conn:
                conn.settimeout(10)
                if office is not None and not (guard() is True and self.pairs.paired(addr, conn)):
                    tick("unpaired")
                    return
                super().finish_request(conn, addr)

    if office is not None:
        front, upstream = office["front"], office["upstream"]
        if office != office_plan(front[0], office["network"], upstream[1], front[1]):
            raise ValueError("办公网网关配置不符")
    local = ("127.0.0.1", 0) if office is None else office["upstream"]
    if type(rehearse) is not bool or (rehearse and office is not None):
        raise ValueError("回环演练不接受外部地址或目标")
    if admitted is not None and (office is None or not callable(admitted)):
        raise ValueError("无效的来源就绪条件")
    if office is not None and access is None:
        raise ValueError("没有已登记的访问来源")
    if access is not None:
        if office is None or rehearse or type(access) is not tuple or len(access) != 2:
            raise ValueError("缺少已授权的独立入口")
        peer, guard = access
        checked_peers(office, peer)
        if type(peer) is tuple and admitted is None:
            raise ValueError("缺少办公网绑定后的就绪核验")
        if not callable(guard) or guard() is not True:
            raise ValueError("现场授权或监管已失效")
    from contextlib import ExitStack
    with Local(local, Handler) as server, ExitStack() as stack:
        if office is not None:
            server.pairs = _Upstream(local)
        origin = f"https://127.0.0.1:{server.server_port}" if office is None else office["origin"]
        if rehearse:
            if server.server_port in (18443,15884,8899):
                raise ValueError("测试监听端口冲突")
            origin = stack.enter_context(_loopback_front(server,lane,tick))
        if access is not None:
            origin = stack.enter_context(_loopback_front(server, lane, tick, site=office, access=access, admitted=admitted))
        entry = Entry(*factory(origin))
        thread = Thread(target=server.serve_forever, args=(.1,), name="studio-https")
        thread.start()
        try:
            yield origin, thread
        finally:
            try:
                stack.close()
            finally:
                server.shutdown()
                thread.join()


@contextmanager
def _loopback_front(backend, lane, tick, *, site=None, access=None, admitted=None):
    """Retain the backend socket until all front connections have drained."""
    from socketserver import BaseRequestHandler, ThreadingTCPServer
    from threading import Event

    upstream = backend.socket.getsockname()
    if upstream[0] != "127.0.0.1" or not backend.socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
        raise ValueError("上游必须是本次已绑定的回环入口")
    address_pair = ("127.0.0.1", 0)
    if site is not None:
        peer, guard = access
        peers = checked_peers(site, peer)
        if upstream != site["upstream"] or guard() is not True:
            raise ValueError("回环上游或现场授权不符")
        address_pair = site["front"]
    elif access is not None:
        raise ValueError("没有办公网计划")
    stop = Event()
    slots = BoundedSemaphore(8)

    class Connection(BaseRequestHandler):
        def handle(self):
            def live():
                return (not stop.is_set() and not lane.stopping.is_set() and lane.valid()
                        and (site is None or guard() is True))
            if site is not None:
                try:
                    def connected(front, back):
                        tick("pair", front=front, back=back, peer_checked=True)
                    remote = self.request.getpeername()
                    if remote != self.client_address or not member(site, self.request.getsockname(), remote, peers):
                        raise ValueError("来源与已接收连接不匹配")
                    # Preserve the selected endpoint for both checks around the upstream dial.
                    forward_pair(self.request, site, live, peer=remote[0], connected=connected, dial=backend.pairs.dial)
                except (OSError, ValueError) as exc:
                    tick("pair_closed", kind=type(exc).__name__)
                return
            if self.client_address[0]!="127.0.0.1" or not live():
                return
            try:
                with socket.create_connection(upstream,timeout=3) as remote:
                    if (remote.getpeername()!=upstream or backend.socket.getsockname()!=upstream
                            or not live()):
                        raise ConnectionError("转发身份失效")
                    tick("pair",front=self.client_address[1],back=remote.getsockname()[1])
                    pump(self.request,remote,live)
            except (OSError,ValueError) as exc:
                tick("pair_closed",kind=type(exc).__name__)

    class Front(ThreadingTCPServer):
        daemon_threads = False
        allow_reuse_address = False
        request_queue_size = 8

        def server_bind(self):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            super().server_bind()

        def verify_request(self, request, address):
            if site is None:
                return address[0] == "127.0.0.1"
            return ((admitted is None or admitted() is True)
                    and address == request.getpeername() and guard() is True
                    and member(site, request.getsockname(), address, peers))

        def service_actions(self):
            if site is not None and guard() is not True:
                stop.set()
                lane.stopping.set()

        def process_request(self,request,address):
            if not slots.acquire(False):
                self.shutdown_request(request)
                return
            try:
                super().process_request(request,address)
            except BaseException:
                slots.release()
                raise

        def process_request_thread(self,request,address):
            try:
                super().process_request_thread(request,address)
            finally:
                slots.release()

    with Front(address_pair,Connection) as front:
        address,port=front.server_address
        if site is not None:
            if (address, port) != site["front"] or guard() is not True:
                raise ValueError("监听归属已变")
        elif address!="127.0.0.1" or port in (upstream[1],18443,15884,8899):
            raise ValueError("前端端口不符合回环演练要求")
        thread=Thread(target=front.serve_forever,args=(.1,),name="studio-loopback")
        thread.start()
        try:
            tick("relay_ready",front=port,backend=upstream[1])
            yield site["origin"] if site is not None else f"https://127.0.0.1:{port}"
        finally:
            stop.set()
            front.shutdown()
            thread.join()


def peer_allowed(plan, local, remote):
    """Called on accepted socket addresses, never on application headers."""
    front, upstream = plan["front"], plan["upstream"]
    bound = office_plan(front[0], plan["network"], upstream[1], front[1])
    if bound != plan or local != front:
        return False
    peer = ipaddress.IPv4Address(remote[0])
    net = ipaddress.IPv4Network(plan["network"])
    return (peer in net and peer not in (net.network_address,net.broadcast_address)
            and not peer.is_loopback and not peer.is_unspecified and not peer.is_multicast
            and type(remote[1]) is int and 0 < remote[1] <= 65535)


def check_peer(plan, peer):
    host, port = plan["front"]
    if (type(peer) is not str or peer == host or port != 18443
            or plan["upstream"][1] in (15884, 8899, port)
            or not peer_allowed(plan, plan["front"], (peer, 1))):
        raise ValueError("二机地址或端口无效")


def exact_peer(plan, local, remote, peer):
    check_peer(plan, peer)
    return remote[0] == peer and peer_allowed(plan, local, remote)


def checked_peers(plan, value):
    """Original single-peer API or an immutable set of separately approved endpoints."""
    values = (value,) if type(value) is str else value
    if type(values) is not tuple or not values or any(type(ip) is not str for ip in values):
        raise ValueError("必须逐个登记 IPv4 来源")
    for ip in values:
        check_peer(plan, ip)
        if str(ipaddress.IPv4Address(ip)) != ip:
            raise ValueError("来源格式不唯一")
    if len(set(values)) != len(values):
        raise ValueError("重复来源")
    return frozenset(values)


def member(plan, local, remote, peers):
    return (type(peers) is frozenset and type(remote) is tuple and len(remote) == 2
            and remote[0] in peers and exact_peer(plan, local, remote, remote[0]))


def forward_pair(client, plan, running, *, peer=None, connected=None, dial=None):
    """One opaque TCP connection per accepted peer. No listener or TLS secrets here."""
    if not running() or not exact_peer(plan, client.getsockname(), client.getpeername(), peer):
        raise ValueError("办公网入口或客户端范围不符")
    with (dial or socket.create_connection)(plan["upstream"], timeout=4) as server:
        if server.getpeername() != plan["upstream"]:
            raise ValueError("回环上游不符")
        if not running() or not exact_peer(plan, client.getsockname(), client.getpeername(), peer):
            raise ValueError("来源或授权已变")
        if connected:
            connected(client.getpeername()[1], server.getsockname()[1])
        pump(client, server, running)


def pump(client, server, running):
    """Bounded buffers, no retry on another socket. Propagate each half-close after draining."""
    import select
    import time
    pair = {client: server, server: client}
    buffers = {s: bytearray() for s in pair}
    readers = set(pair)
    closed = set()
    for s in pair:
        s.setblocking(False)
    deadline = time.monotonic() + 40
    while readers or any(buffers.values()):
        if not running() or time.monotonic() >= deadline:
            raise TimeoutError("转发中断")
        waiting = [s for s in readers if not buffers[pair[s]]]
        sending = [s for s in pair if buffers[s]]
        ready, writable, failed = select.select(waiting, sending, list(pair), .25)
        if failed:
            raise ConnectionError("转发连接异常")
        for s in ready:
            data = s.recv(65536)
            if not data:
                readers.remove(s)
            else:
                buffers[pair[s]].extend(data)
                deadline = time.monotonic() + 40
        for s in writable:
            sent = s.send(buffers[s])
            if sent <= 0:
                raise ConnectionError("转发写入失败")
            del buffers[s][:sent]
            deadline = time.monotonic() + 40
        for s in pair:
            if pair[s] not in readers and not buffers[s] and s not in closed:
                s.shutdown(socket.SHUT_WR)
                closed.add(s)

