/*
 * Zero-dependency HTTP/1.1 keep-alive & SSE benchmark load generator.
 *
 * Uses epoll across worker threads so a small number of dedicated CPU cores
 * easily saturates servers on separate cores while validating every response
 * (status, required headers, body size/contents, or every SSE event in order).
 *
 * Build: clang -O3 -Wall -Wextra -pthread -o loadgen tools/bench/loadgen.c
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define MAX_HEADERS 32
#define MAX_CONTAINS 16
#define MAX_EVENTS 256
#define STEADY_RESERVOIR 200000

static volatile sig_atomic_t g_stop = 0;

static void on_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static int set_nonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags < 0) return -1;
    return fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

static int connect_server(const char *host, uint16_t port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    int one = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    if (inet_pton(AF_INET, host, &addr.sin_addr) != 1) {
        close(fd);
        return -1;
    }
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1;
    }
    if (set_nonblocking(fd) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static const char *find_ci_substr(const char *hay, size_t hay_len, const char *needle) {
    size_t nlen = strlen(needle);
    if (nlen == 0) return hay;
    if (nlen > hay_len) return NULL;
    for (size_t i = 0; i + nlen <= hay_len; i++) {
        size_t j = 0;
        while (j < nlen && tolower((unsigned char)hay[i + j]) == tolower((unsigned char)needle[j])) {
            j++;
        }
        if (j == nlen) return hay + i;
    }
    return NULL;
}

static const char *find_mem(const char *hay, size_t hay_len, const char *needle, size_t nlen) {
    if (nlen == 0) return hay;
    if (nlen > hay_len) return NULL;
    for (size_t i = 0; i + nlen <= hay_len; i++) {
        if (hay[i] == needle[0] && memcmp(hay + i, needle, nlen) == 0) {
            return hay + i;
        }
    }
    return NULL;
}

/* ---------- Dummy calibration HTTP/1.1 keep-alive server ---------- */

static const char DUMMY_RESP[] =
    "HTTP/1.1 200 OK\r\n"
    "content-type: application/json\r\n"
    "x-request-id: req-from-server\r\n"
    "content-length: 119\r\n"
    "\r\n"
    "{\"city\":{\"createdAt\":1790856000,\"id\":\"c-00000050\",\"name\":\"city-49\",\"population\":49,\"updatedAt\":\"2026-10-01T12:00:00Z\"}}";

typedef struct {
    int fd;
    char inbuf[4096];
    size_t inlen;
    size_t outoff;
    bool sending;
} dummy_conn_t;

static int run_dummy_server(const char *host, uint16_t port) {
    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);

    int lfd = socket(AF_INET, SOCK_STREAM, 0);
    if (lfd < 0) {
        perror("socket");
        return 1;
    }
    int one = 1;
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    setsockopt(lfd, SOL_SOCKET, SO_REUSEPORT, &one, sizeof(one));
    set_nonblocking(lfd);

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    if (inet_pton(AF_INET, host, &addr.sin_addr) != 1) {
        fprintf(stderr, "bad host: %s\n", host);
        return 1;
    }
    if (bind(lfd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        perror("bind");
        return 1;
    }
    if (listen(lfd, 1024) != 0) {
        perror("listen");
        return 1;
    }
    socklen_t alen = sizeof(addr);
    getsockname(lfd, (struct sockaddr *)&addr, &alen);
    printf("listening on %s:%u\n", host, (unsigned)ntohs(addr.sin_port));
    fflush(stdout);

    int ep = epoll_create1(0);
    struct epoll_event ev;
    ev.events = EPOLLIN;
    ev.data.ptr = NULL;
    epoll_ctl(ep, EPOLL_CTL_ADD, lfd, &ev);

    size_t resp_len = strlen(DUMMY_RESP);
    struct epoll_event events[MAX_EVENTS];

    while (!g_stop) {
        int n = epoll_wait(ep, events, MAX_EVENTS, 100);
        for (int i = 0; i < n; i++) {
            if (events[i].data.ptr == NULL) {
                for (;;) {
                    int cfd = accept(lfd, NULL, NULL);
                    if (cfd < 0) break;
                    setsockopt(cfd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
                    set_nonblocking(cfd);
                    dummy_conn_t *c = calloc(1, sizeof(*c));
                    c->fd = cfd;
                    struct epoll_event cev;
                    cev.events = EPOLLIN;
                    cev.data.ptr = c;
                    epoll_ctl(ep, EPOLL_CTL_ADD, cfd, &cev);
                }
                continue;
            }
            dummy_conn_t *c = (dummy_conn_t *)events[i].data.ptr;
            bool drop = false;
            if (events[i].events & (EPOLLERR | EPOLLHUP)) {
                drop = true;
            }
            if (!drop && (events[i].events & EPOLLIN)) {
                for (;;) {
                    ssize_t r = recv(c->fd, c->inbuf + c->inlen, sizeof(c->inbuf) - c->inlen, 0);
                    if (r > 0) {
                        c->inlen += (size_t)r;
                        if (c->inlen >= 4 && find_mem(c->inbuf, c->inlen, "\r\n\r\n", 4) != NULL) {
                            c->inlen = 0;
                            c->sending = true;
                            c->outoff = 0;
                            break;
                        }
                        if (c->inlen == sizeof(c->inbuf)) {
                            drop = true;
                            break;
                        }
                    } else if (r == 0) {
                        drop = true;
                        break;
                    } else {
                        if (errno == EAGAIN || errno == EWOULDBLOCK) break;
                        drop = true;
                        break;
                    }
                }
            }
            if (!drop && c->sending) {
                while (c->outoff < resp_len) {
                    ssize_t w = send(c->fd, DUMMY_RESP + c->outoff, resp_len - c->outoff, MSG_NOSIGNAL);
                    if (w > 0) {
                        c->outoff += (size_t)w;
                    } else if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
                        struct epoll_event cev;
                        cev.events = EPOLLIN | EPOLLOUT;
                        cev.data.ptr = c;
                        epoll_ctl(ep, EPOLL_CTL_MOD, c->fd, &cev);
                        break;
                    } else {
                        drop = true;
                        break;
                    }
                }
                if (!drop && c->outoff == resp_len) {
                    c->sending = false;
                    struct epoll_event cev;
                    cev.events = EPOLLIN;
                    cev.data.ptr = c;
                    epoll_ctl(ep, EPOLL_CTL_MOD, c->fd, &cev);
                }
            }
            if (drop) {
                epoll_ctl(ep, EPOLL_CTL_DEL, c->fd, NULL);
                close(c->fd);
                free(c);
            }
        }
    }
    close(ep);
    close(lfd);
    return 0;
}

/* ---------- Benchmark configuration ---------- */

typedef struct {
    const char *host;
    uint16_t port;
    int conns;
    int threads;
    double warmup_sec;
    double duration_sec;
    double max_duration_sec;
    uint64_t min_reqs;
    bool steady;
    bool sse;
    int sse_streams;
    int expect_events;
    int expect_status;
    size_t expect_min_bytes;
    size_t expect_max_bytes;
    bool expect_json_object;
    const char *expect_headers[MAX_HEADERS];
    int expect_header_count;
    const char *expect_contains[MAX_CONTAINS];
    int expect_contains_count;
    char *req_buf;
    size_t req_len;
    bool conn_close_req;
    char **req_pool;
    size_t *req_pool_lens;
    size_t req_pool_count;
} config_t;

typedef enum {
    ST_WRITE = 0,
    ST_READ_HEAD = 1,
    ST_READ_BODY_CL = 2,
    ST_READ_CHUNK_SIZE = 3,
    ST_READ_CHUNK_DATA = 4,
    ST_READ_CHUNK_CRLF = 5,
    ST_READ_CHUNK_TRAILER = 6,
} conn_state_t;

typedef struct {
    int fd;
    conn_state_t state;
    size_t write_off;
    const char *cur_req;
    size_t cur_req_len;
    uint64_t req_seq;
    uint64_t req_start_ns;
    bool req_measured;

    char *rx;
    size_t rx_cap;
    size_t rx_len;
    size_t parse_pos;

    int status;
    bool is_chunked;
    bool conn_close;
    size_t content_length;
    size_t header_end;
    size_t chunk_rem;

    char *body;
    size_t body_cap;
    size_t body_len;
} conn_t;

typedef struct {
    const config_t *cfg;
    int tid;
    int num_conns;
    uint64_t measure_start_ns;
    uint64_t measure_end_ns;
    uint64_t hard_end_ns;

    uint64_t completed;
    uint64_t errors;
    uint64_t bytes_read;
    char error_sample[256];

    uint64_t *latencies;
    size_t lat_len;
    size_t lat_cap;
    uint64_t rng_state;

    uint64_t first_done_ns;
    uint64_t last_done_ns;
} worker_t;

static void record_error(worker_t *w, const char *msg) {
    if (w->errors == 0) {
        snprintf(w->error_sample, sizeof(w->error_sample), "%s", msg);
    }
    w->errors++;
}

static void record_latency(worker_t *w, uint64_t lat_ns) {
    if (w->cfg->steady) {
        if (w->lat_len < STEADY_RESERVOIR) {
            w->latencies[w->lat_len++] = lat_ns;
        } else {
            w->rng_state = w->rng_state * 6364136223846793005ULL + 1442695040888963407ULL;
            uint64_t idx = (w->rng_state >> 16) % (w->completed + 1);
            if (idx < STEADY_RESERVOIR) {
                w->latencies[idx] = lat_ns;
            }
        }
        return;
    }
    if (w->lat_len == w->lat_cap) {
        size_t next = w->lat_cap ? w->lat_cap * 2 : 65536;
        uint64_t *p = realloc(w->latencies, next * sizeof(uint64_t));
        if (!p) return;
        w->latencies = p;
        w->lat_cap = next;
    }
    w->latencies[w->lat_len++] = lat_ns;
}

static void ensure_buf(char **buf, size_t *cap, size_t need) {
    if (need <= *cap) return;
    size_t next = *cap ? *cap : 4096;
    while (next < need) next *= 2;
    char *p = realloc(*buf, next);
    if (!p) {
        fprintf(stderr, "oom\n");
        exit(2);
    }
    *buf = p;
    *cap = next;
}

static void body_append(conn_t *c, const char *src, size_t n) {
    if (n == 0) return;
    ensure_buf(&c->body, &c->body_cap, c->body_len + n + 1);
    memcpy(c->body + c->body_len, src, n);
    c->body_len += n;
    c->body[c->body_len] = '\0';
}

static bool validate_response(worker_t *w, const conn_t *c) {
    const config_t *cfg = w->cfg;
    char msg[256];
    if (c->status != cfg->expect_status) {
        snprintf(msg, sizeof(msg), "status %d != expected %d", c->status, cfg->expect_status);
        record_error(w, msg);
        return false;
    }
    for (int i = 0; i < cfg->expect_header_count; i++) {
        if (!find_ci_substr(c->rx, c->header_end, cfg->expect_headers[i])) {
            snprintf(msg, sizeof(msg), "missing header '%s'", cfg->expect_headers[i]);
            record_error(w, msg);
            return false;
        }
    }
    if (c->body_len < cfg->expect_min_bytes) {
        snprintf(msg, sizeof(msg), "body too small: %zu < %zu", c->body_len, cfg->expect_min_bytes);
        record_error(w, msg);
        return false;
    }
    if (cfg->expect_max_bytes > 0 && c->body_len > cfg->expect_max_bytes) {
        snprintf(msg, sizeof(msg), "body too large: %zu > %zu", c->body_len, cfg->expect_max_bytes);
        record_error(w, msg);
        return false;
    }
    if (cfg->expect_json_object) {
        if (c->body_len < 2 || c->body[0] != '{' || c->body[c->body_len - 1] != '}') {
            snprintf(msg, sizeof(msg), "body not JSON object (len=%zu, first=0x%02x, last=0x%02x)",
                     c->body_len,
                     c->body_len ? (unsigned char)c->body[0] : 0,
                     c->body_len ? (unsigned char)c->body[c->body_len - 1] : 0);
            record_error(w, msg);
            return false;
        }
    }
    for (int i = 0; i < cfg->expect_contains_count; i++) {
        const char *needle = cfg->expect_contains[i];
        if (!find_mem(c->body ? c->body : "", c->body_len, needle, strlen(needle))) {
            snprintf(msg, sizeof(msg), "body missing '%s'", needle);
            record_error(w, msg);
            return false;
        }
    }
    return true;
}

static bool parse_headers(worker_t *w, conn_t *c) {
    const char *end = find_mem(c->rx, c->rx_len, "\r\n\r\n", 4);
    if (!end) return false;
    c->header_end = (size_t)(end - c->rx) + 4;

    if (c->header_end < 12 || strncmp(c->rx, "HTTP/1.", 7) != 0) {
        record_error(w, "malformed status line");
        return false;
    }
    c->status = atoi(c->rx + 9);
    c->is_chunked = false;
    c->conn_close = false;
    c->content_length = 0;
    bool has_cl = false;

    const char *p = find_mem(c->rx, c->header_end, "\r\n", 2);
    if (p) p += 2;
    while (p && p < end) {
        const char *eol = find_mem(p, (size_t)(end - p), "\r\n", 2);
        size_t line_len = eol ? (size_t)(eol - p) : (size_t)(end - p);
        const char *colon = memchr(p, ':', line_len);
        if (colon) {
            size_t klen = (size_t)(colon - p);
            const char *val = colon + 1;
            size_t vlen = line_len - klen - 1;
            while (vlen > 0 && (*val == ' ' || *val == '\t')) {
                val++;
                vlen--;
            }
            if (klen == 14 && strncasecmp(p, "content-length", 14) == 0) {
                c->content_length = (size_t)strtoull(val, NULL, 10);
                has_cl = true;
            } else if (klen == 17 && strncasecmp(p, "transfer-encoding", 17) == 0) {
                if (find_ci_substr(val, vlen, "chunked")) {
                    c->is_chunked = true;
                }
            } else if (klen == 10 && strncasecmp(p, "connection", 10) == 0) {
                if (find_ci_substr(val, vlen, "close")) {
                    c->conn_close = true;
                }
            }
        }
        if (!eol) break;
        p = eol + 2;
    }
    c->parse_pos = c->header_end;
    c->body_len = 0;
    if (c->is_chunked) {
        c->state = ST_READ_CHUNK_SIZE;
    } else if (has_cl || c->status == 204 || c->status == 304) {
        c->state = ST_READ_BODY_CL;
    } else {
        c->state = ST_READ_BODY_CL;
    }
    return true;
}

/* Returns 1 when a full response finished, 0 when more data needed, -1 on protocol error. */
static int advance_response(worker_t *w, conn_t *c) {
    for (;;) {
        if (c->state == ST_READ_HEAD) {
            if (!parse_headers(w, c)) {
                return w->errors > 0 && c->rx_len >= 12 && strncmp(c->rx, "HTTP/1.", 7) != 0 ? -1 : 0;
            }
        }
        if (c->state == ST_READ_BODY_CL) {
            size_t avail = c->rx_len - c->parse_pos;
            if (avail < c->content_length) return 0;
            if (c->content_length > 0) {
                body_append(c, c->rx + c->parse_pos, c->content_length);
                c->parse_pos += c->content_length;
            }
            if (c->parse_pos != c->rx_len) {
                record_error(w, "unexpected trailing bytes after content-length body");
                return -1;
            }
            return 1;
        }
        if (c->state == ST_READ_CHUNK_SIZE) {
            size_t avail = c->rx_len - c->parse_pos;
            const char *eol = find_mem(c->rx + c->parse_pos, avail, "\r\n", 2);
            if (!eol) return 0;
            char *endptr = NULL;
            unsigned long long sz = strtoull(c->rx + c->parse_pos, &endptr, 16);
            if (endptr == c->rx + c->parse_pos) {
                record_error(w, "invalid chunk size");
                return -1;
            }
            c->parse_pos = (size_t)(eol - c->rx) + 2;
            c->chunk_rem = (size_t)sz;
            c->state = (sz == 0) ? ST_READ_CHUNK_TRAILER : ST_READ_CHUNK_DATA;
        }
        if (c->state == ST_READ_CHUNK_DATA) {
            size_t avail = c->rx_len - c->parse_pos;
            if (avail == 0) return 0;
            size_t take = avail < c->chunk_rem ? avail : c->chunk_rem;
            body_append(c, c->rx + c->parse_pos, take);
            c->parse_pos += take;
            c->chunk_rem -= take;
            if (c->chunk_rem == 0) {
                c->state = ST_READ_CHUNK_CRLF;
            }
        }
        if (c->state == ST_READ_CHUNK_CRLF) {
            if (c->rx_len - c->parse_pos < 2) return 0;
            if (c->rx[c->parse_pos] != '\r' || c->rx[c->parse_pos + 1] != '\n') {
                record_error(w, "missing CRLF after chunk");
                return -1;
            }
            c->parse_pos += 2;
            c->state = ST_READ_CHUNK_SIZE;
        }
        if (c->state == ST_READ_CHUNK_TRAILER) {
            size_t avail = c->rx_len - c->parse_pos;
            if (avail < 2) return 0;
            if (c->rx[c->parse_pos] == '\r' && c->rx[c->parse_pos + 1] == '\n') {
                c->parse_pos += 2;
                return 1;
            }
            const char *end = find_mem(c->rx + c->parse_pos, avail, "\r\n\r\n", 4);
            if (!end) return 0;
            c->parse_pos = (size_t)(end - c->rx) + 4;
            return 1;
        }
    }
}

static void start_request(worker_t *w, conn_t *c, int ep) {
    uint64_t t = now_ns();
    c->state = ST_WRITE;
    c->write_off = 0;
    if (w->cfg->req_pool_count > 0) {
        size_t idx = (size_t)((c->req_seq + (uint64_t)w->tid * 131u) % w->cfg->req_pool_count);
        c->cur_req = w->cfg->req_pool[idx];
        c->cur_req_len = w->cfg->req_pool_lens[idx];
        c->req_seq++;
    } else {
        c->cur_req = w->cfg->req_buf;
        c->cur_req_len = w->cfg->req_len;
    }
    c->rx_len = 0;
    c->parse_pos = 0;
    c->body_len = 0;
    c->req_start_ns = t;
    c->req_measured = (t >= w->measure_start_ns);
    struct epoll_event ev;
    ev.events = EPOLLOUT | EPOLLIN;
    ev.data.ptr = c;
    epoll_ctl(ep, EPOLL_CTL_MOD, c->fd, &ev);
}

static bool reconnect_conn(worker_t *w, conn_t *c, int ep) {
    if (c->fd >= 0) {
        epoll_ctl(ep, EPOLL_CTL_DEL, c->fd, NULL);
        close(c->fd);
        c->fd = -1;
    }
    int fd = connect_server(w->cfg->host, w->cfg->port);
    if (fd < 0) {
        record_error(w, "reconnect failed");
        return false;
    }
    c->fd = fd;
    struct epoll_event ev;
    ev.events = EPOLLOUT | EPOLLIN;
    ev.data.ptr = c;
    epoll_ctl(ep, EPOLL_CTL_ADD, fd, &ev);
    return true;
}

static void *worker_main(void *arg) {
    worker_t *w = (worker_t *)arg;
    const config_t *cfg = w->cfg;
    w->rng_state = 0x9e3779b97f4a7c15ULL ^ (uint64_t)(w->tid + 1);
    if (cfg->steady) {
        w->latencies = malloc(STEADY_RESERVOIR * sizeof(uint64_t));
        w->lat_cap = STEADY_RESERVOIR;
    }

    int ep = epoll_create1(0);
    conn_t *conns = calloc((size_t)w->num_conns, sizeof(conn_t));
    int active = 0;

    for (int i = 0; i < w->num_conns; i++) {
        conns[i].fd = connect_server(cfg->host, cfg->port);
        if (conns[i].fd < 0) {
            record_error(w, "initial connect failed");
            continue;
        }
        ensure_buf(&conns[i].rx, &conns[i].rx_cap, 8192);
        ensure_buf(&conns[i].body, &conns[i].body_cap, 4096);
        struct epoll_event ev;
        ev.events = EPOLLOUT | EPOLLIN;
        ev.data.ptr = &conns[i];
        epoll_ctl(ep, EPOLL_CTL_ADD, conns[i].fd, &ev);
        start_request(w, &conns[i], ep);
        active++;
    }

    uint64_t min_per_worker = (cfg->min_reqs + (uint64_t)cfg->threads - 1) / (uint64_t)cfg->threads;
    struct epoll_event events[MAX_EVENTS];

    while (active > 0 && !g_stop) {
        uint64_t tnow = now_ns();
        bool stopping = (tnow >= w->measure_end_ns && w->completed >= min_per_worker) ||
                        (tnow >= w->hard_end_ns);
        int timeout_ms = stopping ? 50 : 20;
        int n = epoll_wait(ep, events, MAX_EVENTS, timeout_ms);
        if (n == 0) {
            tnow = now_ns();
            if ((tnow >= w->measure_end_ns && w->completed >= min_per_worker) || tnow >= w->hard_end_ns) {
                /* Check if any connections are still mid-flight after 2s grace. */
                if (tnow >= w->hard_end_ns + 2000000000ULL) {
                    for (int i = 0; i < w->num_conns; i++) {
                        if (conns[i].fd >= 0) {
                            record_error(w, "timed out waiting for response");
                        }
                    }
                    break;
                }
            }
            continue;
        }
        for (int i = 0; i < n; i++) {
            conn_t *c = (conn_t *)events[i].data.ptr;
            if (events[i].events & (EPOLLERR | EPOLLHUP)) {
                record_error(w, "socket error/hup");
                epoll_ctl(ep, EPOLL_CTL_DEL, c->fd, NULL);
                close(c->fd);
                c->fd = -1;
                active--;
                continue;
            }
            if (c->state == ST_WRITE && (events[i].events & EPOLLOUT)) {
                while (c->write_off < c->cur_req_len) {
                    ssize_t sent = send(c->fd, c->cur_req + c->write_off,
                                        c->cur_req_len - c->write_off, MSG_NOSIGNAL);
                    if (sent > 0) {
                        c->write_off += (size_t)sent;
                    } else if (sent < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
                        break;
                    } else {
                        record_error(w, "send error");
                        epoll_ctl(ep, EPOLL_CTL_DEL, c->fd, NULL);
                        close(c->fd);
                        c->fd = -1;
                        active--;
                        break;
                    }
                }
                if (c->fd >= 0 && c->write_off == c->cur_req_len) {
                    c->state = ST_READ_HEAD;
                    struct epoll_event ev;
                    ev.events = EPOLLIN;
                    ev.data.ptr = c;
                    epoll_ctl(ep, EPOLL_CTL_MOD, c->fd, &ev);
                }
            }
            if (c->fd >= 0 && c->state != ST_WRITE && (events[i].events & EPOLLIN)) {
                bool drop = false;
                for (;;) {
                    if (c->rx_cap - c->rx_len < 4096) {
                        ensure_buf(&c->rx, &c->rx_cap, c->rx_cap ? c->rx_cap * 2 : 16384);
                    }
                    ssize_t r = recv(c->fd, c->rx + c->rx_len, c->rx_cap - c->rx_len, 0);
                    if (r > 0) {
                        c->rx_len += (size_t)r;
                        w->bytes_read += (uint64_t)r;
                    } else if (r == 0) {
                        record_error(w, "unexpected EOF from server");
                        drop = true;
                        break;
                    } else {
                        if (errno == EAGAIN || errno == EWOULDBLOCK) break;
                        record_error(w, "recv error");
                        drop = true;
                        break;
                    }
                }
                if (!drop) {
                    int done = advance_response(w, c);
                    if (done < 0) {
                        drop = true;
                    } else if (done == 1) {
                        uint64_t tend = now_ns();
                        validate_response(w, c);
                        if (c->req_measured) {
                            if (w->first_done_ns == 0) w->first_done_ns = tend;
                            w->last_done_ns = tend;
                            w->completed++;
                            record_latency(w, tend - c->req_start_ns);
                        }
                        bool done_now = (tend >= w->measure_end_ns && w->completed >= min_per_worker) ||
                                        (tend >= w->hard_end_ns) || g_stop;
                        if (done_now) {
                            epoll_ctl(ep, EPOLL_CTL_DEL, c->fd, NULL);
                            close(c->fd);
                            c->fd = -1;
                            active--;
                        } else {
                            if (c->conn_close) {
                                if (!reconnect_conn(w, c, ep)) {
                                    active--;
                                    continue;
                                }
                            }
                            start_request(w, c, ep);
                        }
                    }
                }
                if (drop && c->fd >= 0) {
                    epoll_ctl(ep, EPOLL_CTL_DEL, c->fd, NULL);
                    close(c->fd);
                    c->fd = -1;
                    active--;
                }
            }
        }
    }

    for (int i = 0; i < w->num_conns; i++) {
        if (conns[i].fd >= 0) close(conns[i].fd);
        free(conns[i].rx);
        free(conns[i].body);
    }
    free(conns);
    close(ep);
    return NULL;
}

static int cmp_u64(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a;
    uint64_t y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}

static double percentile_us(const uint64_t *sorted, size_t n, double p) {
    if (n == 0) return 0.0;
    double idx = p * (double)(n - 1);
    size_t lo = (size_t)idx;
    size_t hi = lo + 1 < n ? lo + 1 : lo;
    double frac = idx - (double)lo;
    double ns = (double)sorted[lo] * (1.0 - frac) + (double)sorted[hi] * frac;
    return ns / 1000.0;
}

static void print_json_escaped(const char *s) {
    putchar('"');
    for (; *s; s++) {
        if (*s == '"' || *s == '\\') putchar('\\');
        if ((unsigned char)*s < 0x20) {
            printf("\\u%04x", (unsigned char)*s);
        } else {
            putchar(*s);
        }
    }
    putchar('"');
}

/* ---------- SSE Streaming Benchmark ---------- */

typedef struct {
    char *buf;
    size_t len;
    size_t cap;
    uint64_t ttfe_ns;
    int events_seen;
    bool completed;
    bool failed;
    char error[256];
} sse_parser_t;

static void sse_feed(sse_parser_t *p, const char *data, size_t n, uint64_t req_start_ns) {
    if (p->failed || n == 0) return;
    ensure_buf(&p->buf, &p->cap, p->len + n + 1);
    memcpy(p->buf + p->len, data, n);
    p->len += n;
    p->buf[p->len] = '\0';

    for (;;) {
        const char *sep = find_mem(p->buf, p->len, "\n\n", 2);
        if (!sep) break;
        size_t flen = (size_t)(sep - p->buf);
        const char *frame = p->buf;

        /* Parse event: and data: lines in frame (ignore comment heartbeats starting with ':') */
        char ev_name[64] = {0};
        char ev_data[512] = {0};
        const char *cur = frame;
        const char *fend = frame + flen;
        while (cur < fend) {
            const char *nl = memchr(cur, '\n', (size_t)(fend - cur));
            size_t llen = nl ? (size_t)(nl - cur) : (size_t)(fend - cur);
            if (llen > 0 && cur[llen - 1] == '\r') llen--;
            if (llen >= 6 && strncmp(cur, "event:", 6) == 0) {
                const char *v = cur + 6;
                size_t vl = llen - 6;
                while (vl > 0 && *v == ' ') { v++; vl--; }
                if (vl >= sizeof(ev_name)) vl = sizeof(ev_name) - 1;
                memcpy(ev_name, v, vl);
                ev_name[vl] = '\0';
            } else if (llen >= 5 && strncmp(cur, "data:", 5) == 0) {
                const char *v = cur + 5;
                size_t vl = llen - 5;
                while (vl > 0 && *v == ' ') { v++; vl--; }
                if (vl >= sizeof(ev_data)) vl = sizeof(ev_data) - 1;
                memcpy(ev_data, v, vl);
                ev_data[vl] = '\0';
            }
            if (!nl) break;
            cur = nl + 1;
        }

        if (strcmp(ev_name, "message") == 0) {
            if (p->events_seen == 0) {
                p->ttfe_ns = now_ns() - req_start_ns;
            }
            char expected[64];
            snprintf(expected, sizeof(expected), "{\"update\":{\"message\":%d}}", p->events_seen);
            if (strcmp(ev_data, expected) != 0) {
                p->failed = true;
                snprintf(p->error, sizeof(p->error), "event %d mismatch: got '%s', expected '%s'",
                         p->events_seen, ev_data, expected);
                return;
            }
            p->events_seen++;
        } else if (strcmp(ev_name, "crucible.complete") == 0) {
            p->completed = true;
        } else if (ev_name[0] != '\0') {
            p->failed = true;
            snprintf(p->error, sizeof(p->error), "unexpected SSE event '%s' data='%s'", ev_name, ev_data);
            return;
        }

        size_t consumed = flen + 2;
        memmove(p->buf, p->buf + consumed, p->len - consumed);
        p->len -= consumed;
        p->buf[p->len] = '\0';
    }
}

static int run_sse_bench(const config_t *cfg) {
    int total_runs = cfg->sse_streams + 2; /* 2 warmup streams */
    uint64_t *ttfes = calloc((size_t)cfg->sse_streams, sizeof(uint64_t));
    uint64_t *durations = calloc((size_t)cfg->sse_streams, sizeof(uint64_t));
    int measured = 0;
    uint64_t errors = 0;
    char error_sample[256] = {0};

    struct rusage ru0, ru1;
    getrusage(RUSAGE_SELF, &ru0);
    uint64_t wall0 = now_ns();
    double max_s = (cfg->max_duration_sec > 0.0) ? cfg->max_duration_sec : 60.0;
    uint64_t deadline_ns = wall0 + (uint64_t)(max_s * 1e9);

    int fd = -1;
    char *rx = NULL;
    size_t rx_cap = 0;

    for (int run = 0; run < total_runs; run++) {
        if (g_stop || now_ns() >= deadline_ns) {
            snprintf(error_sample, sizeof(error_sample), "sse aborted/timed out before completing streams (%d/%d)", run, total_runs);
            errors++;
            break;
        }
        if (fd < 0) {
            fd = socket(AF_INET, SOCK_STREAM, 0);
            int one = 1;
            setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
            struct timeval tv;
            tv.tv_sec = 0;
            tv.tv_usec = 500000;
            setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
            setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
            struct sockaddr_in addr;
            memset(&addr, 0, sizeof(addr));
            addr.sin_family = AF_INET;
            addr.sin_port = htons(cfg->port);
            inet_pton(AF_INET, cfg->host, &addr.sin_addr);
            if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
                snprintf(error_sample, sizeof(error_sample), "sse connect failed: %s", strerror(errno));
                errors++;
                close(fd);
                fd = -1;
                break;
            }
        }

        uint64_t t0 = now_ns();
        size_t sent = 0;
        while (sent < cfg->req_len) {
            if (g_stop || now_ns() >= deadline_ns) {
                snprintf(error_sample, sizeof(error_sample), "sse send timed out");
                errors++;
                break;
            }
            ssize_t w = send(fd, cfg->req_buf + sent, cfg->req_len - sent, MSG_NOSIGNAL);
            if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
                continue;
            }
            if (w <= 0) {
                snprintf(error_sample, sizeof(error_sample), "sse send failed");
                errors++;
                break;
            }
            sent += (size_t)w;
        }
        if (errors) break;

        size_t rx_len = 0;
        size_t pos = 0;
        bool head_done = false;
        bool is_chunked = false;
        bool conn_close = false;
        size_t cl = 0;
        size_t body_read = 0;
        int chunk_state = 0; /* 0=size, 1=data, 2=crlf, 3=trailer, 4=done */
        size_t chunk_rem = 0;
        int status = 0;
        sse_parser_t sse;
        memset(&sse, 0, sizeof(sse));

        while (chunk_state != 4) {
            if (g_stop || now_ns() >= deadline_ns) {
                snprintf(error_sample, sizeof(error_sample), "sse recv timed out (events=%d)", sse.events_seen);
                errors++;
                break;
            }
            ensure_buf(&rx, &rx_cap, rx_len + 16384);
            ssize_t r = recv(fd, rx + rx_len, rx_cap - rx_len, 0);
            if (r < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
                continue;
            }
            int qack = 1;
            setsockopt(fd, IPPROTO_TCP, TCP_QUICKACK, &qack, sizeof(qack));
            if (r <= 0) {
                if (!is_chunked && head_done && cl == 0 && sse.completed) {
                    conn_close = true;
                    break;
                }
                snprintf(error_sample, sizeof(error_sample), "sse recv EOF/err (events=%d)", sse.events_seen);
                errors++;
                break;
            }
            rx_len += (size_t)r;

            if (!head_done) {
                const char *hend = find_mem(rx, rx_len, "\r\n\r\n", 4);
                if (!hend) continue;
                size_t header_end = (size_t)(hend - rx) + 4;
                status = atoi(rx + 9);
                if (status != cfg->expect_status) {
                    snprintf(error_sample, sizeof(error_sample), "sse status %d != %d", status, cfg->expect_status);
                    errors++;
                    break;
                }
                if (!find_ci_substr(rx, header_end, "text/event-stream")) {
                    snprintf(error_sample, sizeof(error_sample), "missing text/event-stream header");
                    errors++;
                    break;
                }
                if (find_ci_substr(rx, header_end, "transfer-encoding: chunked") ||
                    find_ci_substr(rx, header_end, "transfer-encoding:chunked")) {
                    is_chunked = true;
                }
                const char *cl_hdr = find_ci_substr(rx, header_end, "content-length:");
                if (cl_hdr) cl = (size_t)strtoull(cl_hdr + 15, NULL, 10);
                if (find_ci_substr(rx, header_end, "connection: close")) conn_close = true;
                pos = header_end;
                head_done = true;
            }

            if (is_chunked) {
                for (;;) {
                    if (chunk_state == 0) {
                        const char *eol = find_mem(rx + pos, rx_len - pos, "\r\n", 2);
                        if (!eol) break;
                        unsigned long long sz = strtoull(rx + pos, NULL, 16);
                        pos = (size_t)(eol - rx) + 2;
                        chunk_rem = (size_t)sz;
                        chunk_state = (sz == 0) ? 3 : 1;
                    } else if (chunk_state == 1) {
                        size_t avail = rx_len - pos;
                        if (avail == 0) break;
                        size_t take = avail < chunk_rem ? avail : chunk_rem;
                        sse_feed(&sse, rx + pos, take, t0);
                        pos += take;
                        chunk_rem -= take;
                        if (chunk_rem == 0) chunk_state = 2;
                    } else if (chunk_state == 2) {
                        if (rx_len - pos < 2) break;
                        pos += 2;
                        chunk_state = 0;
                    } else if (chunk_state == 3) {
                        if (rx_len - pos < 2) break;
                        if (rx[pos] == '\r' && rx[pos + 1] == '\n') {
                            pos += 2;
                            chunk_state = 4;
                            break;
                        }
                        const char *tend = find_mem(rx + pos, rx_len - pos, "\r\n\r\n", 4);
                        if (!tend) break;
                        pos = (size_t)(tend - rx) + 4;
                        chunk_state = 4;
                        break;
                    } else {
                        break;
                    }
                }
            } else {
                size_t avail = rx_len - pos;
                if (avail > 0) {
                    sse_feed(&sse, rx + pos, avail, t0);
                    pos += avail;
                    body_read += avail;
                }
                if (cl > 0 && body_read >= cl) chunk_state = 4;
            }
            if (pos > 0 && pos == rx_len) {
                rx_len = 0;
                pos = 0;
            }
            if (sse.failed) {
                snprintf(error_sample, sizeof(error_sample), "%s", sse.error);
                errors++;
                break;
            }
        }
        uint64_t t1 = now_ns();

        if (!errors && (!sse.completed || sse.events_seen != cfg->expect_events)) {
            snprintf(error_sample, sizeof(error_sample),
                     "sse incomplete: events=%d expected=%d completed=%d",
                     sse.events_seen, cfg->expect_events, (int)sse.completed);
            errors++;
        }
        free(sse.buf);
        if (conn_close && fd >= 0) {
            close(fd);
            fd = -1;
        }
        if (errors) break;

        if (run >= 2) {
            ttfes[measured] = sse.ttfe_ns;
            durations[measured] = t1 - t0;
            measured++;
        }
    }

    if (fd >= 0) close(fd);
    free(rx);

    uint64_t wall1 = now_ns();
    getrusage(RUSAGE_SELF, &ru1);
    double u_sec = (double)(ru1.ru_utime.tv_sec - ru0.ru_utime.tv_sec) +
                   (double)(ru1.ru_utime.tv_usec - ru0.ru_utime.tv_usec) / 1e6;
    double s_sec = (double)(ru1.ru_stime.tv_sec - ru0.ru_stime.tv_sec) +
                   (double)(ru1.ru_stime.tv_usec - ru0.ru_stime.tv_usec) / 1e6;
    double wall_sec = (double)(wall1 - wall0) / 1e9;

    double total_dur_sec = 0.0;
    double *eps = calloc((size_t)(measured ? measured : 1), sizeof(double));
    double ttfe_sum = 0.0;
    for (int i = 0; i < measured; i++) {
        total_dur_sec += (double)durations[i] / 1e9;
        eps[i] = (double)cfg->expect_events / ((double)durations[i] / 1e9);
        ttfe_sum += (double)ttfes[i] / 1000.0;
    }
    qsort(ttfes, (size_t)measured, sizeof(uint64_t), cmp_u64);

    /* Sort eps (small array) */
    for (int i = 0; i < measured; i++) {
        for (int j = i + 1; j < measured; j++) {
            if (eps[j] < eps[i]) { double tmp = eps[i]; eps[i] = eps[j]; eps[j] = tmp; }
        }
    }
    double overall_eps = total_dur_sec > 0 ? ((double)measured * cfg->expect_events) / total_dur_sec : 0.0;
    double med_eps = measured ? eps[measured / 2] : 0.0;
    double min_eps = measured ? eps[0] : 0.0;
    double max_eps = measured ? eps[measured - 1] : 0.0;

    printf("{\"ok\":%s,\"streams\":%d,\"events_per_stream\":%d,\"total_events\":%" PRIu64
           ",\"errors\":%" PRIu64 ",\"error_sample\":",
           (errors == 0 && measured == cfg->sse_streams) ? "true" : "false",
           measured, cfg->expect_events, (uint64_t)measured * (uint64_t)cfg->expect_events, errors);
    print_json_escaped(error_sample);
    printf(",\"ttfe_us\":{\"min\":%.2f,\"p50\":%.2f,\"p95\":%.2f,\"p99\":%.2f,\"max\":%.2f,\"mean\":%.2f}"
           ",\"events_per_sec\":{\"overall\":%.2f,\"median\":%.2f,\"min\":%.2f,\"max\":%.2f}"
           ",\"elapsed_sec\":%.4f,\"cpu_user_sec\":%.4f,\"cpu_sys_sec\":%.4f,\"cpu_pct\":%.2f}\n",
           measured ? (double)ttfes[0] / 1000.0 : 0.0,
           percentile_us(ttfes, (size_t)measured, 0.50),
           percentile_us(ttfes, (size_t)measured, 0.95),
           percentile_us(ttfes, (size_t)measured, 0.99),
           measured ? (double)ttfes[measured - 1] / 1000.0 : 0.0,
           measured ? ttfe_sum / (double)measured : 0.0,
           overall_eps, med_eps, min_eps, max_eps,
           wall_sec, u_sec, s_sec, wall_sec > 0 ? 100.0 * (u_sec + s_sec) / wall_sec : 0.0);

    free(ttfes);
    free(durations);
    free(eps);
    return (errors == 0 && measured == cfg->sse_streams) ? 0 : 1;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);

    config_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.host = "127.0.0.1";
    cfg.port = 0;
    cfg.conns = 1;
    cfg.threads = 0;
    cfg.warmup_sec = 0.5;
    cfg.duration_sec = 3.0;
    cfg.max_duration_sec = 15.0;
    cfg.min_reqs = 50;
    cfg.expect_status = 200;
    cfg.sse_streams = 10;
    cfg.expect_events = 2000;

    const char *method = "GET";
    const char *path = "/";
    const char *headers[MAX_HEADERS];
    int header_count = 0;
    const char *header_pool_file = NULL;
    char *body = NULL;
    size_t body_len = 0;
    bool dummy_server = false;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--dummy-server") == 0 && i + 1 < argc) {
            dummy_server = true;
            cfg.port = (uint16_t)atoi(argv[++i]);
        } else if (strcmp(argv[i], "--host") == 0 && i + 1 < argc) {
            cfg.host = argv[++i];
        } else if (strcmp(argv[i], "--port") == 0 && i + 1 < argc) {
            cfg.port = (uint16_t)atoi(argv[++i]);
        } else if (strcmp(argv[i], "--conns") == 0 && i + 1 < argc) {
            cfg.conns = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--threads") == 0 && i + 1 < argc) {
            cfg.threads = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--warmup") == 0 && i + 1 < argc) {
            cfg.warmup_sec = atof(argv[++i]);
        } else if (strcmp(argv[i], "--duration") == 0 && i + 1 < argc) {
            cfg.duration_sec = atof(argv[++i]);
        } else if (strcmp(argv[i], "--max-duration") == 0 && i + 1 < argc) {
            cfg.max_duration_sec = atof(argv[++i]);
        } else if (strcmp(argv[i], "--min-reqs") == 0 && i + 1 < argc) {
            cfg.min_reqs = strtoull(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--steady") == 0) {
            cfg.steady = true;
        } else if (strcmp(argv[i], "--sse") == 0) {
            cfg.sse = true;
        } else if (strcmp(argv[i], "--streams") == 0 && i + 1 < argc) {
            cfg.sse_streams = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--expect-events") == 0 && i + 1 < argc) {
            cfg.expect_events = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--method") == 0 && i + 1 < argc) {
            method = argv[++i];
        } else if (strcmp(argv[i], "--path") == 0 && i + 1 < argc) {
            path = argv[++i];
        } else if (strcmp(argv[i], "--header") == 0 && i + 1 < argc) {
            if (header_count < MAX_HEADERS) headers[header_count++] = argv[++i];
        } else if (strcmp(argv[i], "--header-pool") == 0 && i + 1 < argc) {
            header_pool_file = argv[++i];
        } else if (strcmp(argv[i], "--conn-close") == 0) {
            cfg.conn_close_req = true;
        } else if (strcmp(argv[i], "--body") == 0 && i + 1 < argc) {
            body = strdup(argv[++i]);
            body_len = strlen(body);
        } else if (strcmp(argv[i], "--expect-status") == 0 && i + 1 < argc) {
            cfg.expect_status = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--expect-header") == 0 && i + 1 < argc) {
            if (cfg.expect_header_count < MAX_HEADERS) cfg.expect_headers[cfg.expect_header_count++] = argv[++i];
        } else if (strcmp(argv[i], "--expect-contains") == 0 && i + 1 < argc) {
            if (cfg.expect_contains_count < MAX_CONTAINS) cfg.expect_contains[cfg.expect_contains_count++] = argv[++i];
        } else if (strcmp(argv[i], "--expect-min-bytes") == 0 && i + 1 < argc) {
            cfg.expect_min_bytes = (size_t)strtoull(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--expect-max-bytes") == 0 && i + 1 < argc) {
            cfg.expect_max_bytes = (size_t)strtoull(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--expect-json-object") == 0) {
            cfg.expect_json_object = true;
        } else {
            fprintf(stderr, "unknown arg: %s\n", argv[i]);
            return 2;
        }
    }

    if (dummy_server) {
        return run_dummy_server(cfg.host, cfg.port);
    }

    if (cfg.threads <= 0) {
        cfg.threads = cfg.conns < 4 ? cfg.conns : 4;
        if (cfg.threads < 1) cfg.threads = 1;
    }
    if (cfg.threads > cfg.conns) cfg.threads = cfg.conns;

    /* Build HTTP/1.1 request buffer(s) once. */
    const char *conn_val = cfg.conn_close_req ? "close" : "keep-alive";
    size_t cap = 1024 + body_len;
    for (int i = 0; i < header_count; i++) cap += strlen(headers[i]) + 4;
    cfg.req_buf = malloc(cap);
    int pos = snprintf(cfg.req_buf, cap,
                       "%s %s HTTP/1.1\r\n"
                       "Host: %s:%u\r\n"
                       "Connection: %s\r\n",
                       method, path, cfg.host, (unsigned)cfg.port, conn_val);
    for (int i = 0; i < header_count; i++) {
        pos += snprintf(cfg.req_buf + pos, cap - (size_t)pos, "%s\r\n", headers[i]);
    }
    if (body_len > 0) {
        pos += snprintf(cfg.req_buf + pos, cap - (size_t)pos, "Content-Length: %zu\r\n", body_len);
    }
    pos += snprintf(cfg.req_buf + pos, cap - (size_t)pos, "\r\n");
    if (body_len > 0) {
        memcpy(cfg.req_buf + pos, body, body_len);
        pos += (int)body_len;
    }
    cfg.req_len = (size_t)pos;

    if (header_pool_file != NULL) {
        FILE *fp = fopen(header_pool_file, "r");
        if (!fp) {
            perror("fopen header-pool");
            return 2;
        }
        size_t pcap = 64;
        cfg.req_pool = malloc(pcap * sizeof(char *));
        cfg.req_pool_lens = malloc(pcap * sizeof(size_t));
        char line[8192];
        while (fgets(line, sizeof(line), fp) != NULL) {
            size_t llen = strlen(line);
            while (llen > 0 && (line[llen - 1] == '\n' || line[llen - 1] == '\r')) line[--llen] = '\0';
            if (llen == 0) continue;
            if (cfg.req_pool_count == pcap) {
                pcap *= 2;
                cfg.req_pool = realloc(cfg.req_pool, pcap * sizeof(char *));
                cfg.req_pool_lens = realloc(cfg.req_pool_lens, pcap * sizeof(size_t));
            }
            size_t rcap = cap + llen + 4;
            char *rbuf = malloc(rcap);
            int rpos = snprintf(rbuf, rcap,
                                "%s %s HTTP/1.1\r\n"
                                "Host: %s:%u\r\n"
                                "Connection: %s\r\n"
                                "%s\r\n",
                                method, path, cfg.host, (unsigned)cfg.port, conn_val, line);
            for (int i = 0; i < header_count; i++) {
                rpos += snprintf(rbuf + rpos, rcap - (size_t)rpos, "%s\r\n", headers[i]);
            }
            if (body_len > 0) {
                rpos += snprintf(rbuf + rpos, rcap - (size_t)rpos, "Content-Length: %zu\r\n", body_len);
            }
            rpos += snprintf(rbuf + rpos, rcap - (size_t)rpos, "\r\n");
            if (body_len > 0) {
                memcpy(rbuf + rpos, body, body_len);
                rpos += (int)body_len;
            }
            cfg.req_pool[cfg.req_pool_count] = rbuf;
            cfg.req_pool_lens[cfg.req_pool_count] = (size_t)rpos;
            cfg.req_pool_count++;
        }
        fclose(fp);
    }
    free(body);

    if (cfg.sse) {
        int rc = run_sse_bench(&cfg);
        free(cfg.req_buf);
        return rc;
    }

    uint64_t t0 = now_ns();
    uint64_t m_start = t0 + (uint64_t)(cfg.warmup_sec * 1e9);
    uint64_t m_end = m_start + (uint64_t)(cfg.duration_sec * 1e9);
    uint64_t hard_end = m_start + (uint64_t)((cfg.max_duration_sec > cfg.duration_sec ? cfg.max_duration_sec : cfg.duration_sec) * 1e9);

    worker_t *workers = calloc((size_t)cfg.threads, sizeof(worker_t));
    pthread_t *pthreads = calloc((size_t)cfg.threads, sizeof(pthread_t));

    struct rusage ru0, ru1;
    getrusage(RUSAGE_SELF, &ru0);
    uint64_t wall0 = now_ns();

    int base = cfg.conns / cfg.threads;
    int rem = cfg.conns % cfg.threads;
    for (int t = 0; t < cfg.threads; t++) {
        workers[t].cfg = &cfg;
        workers[t].tid = t;
        workers[t].num_conns = base + (t < rem ? 1 : 0);
        workers[t].measure_start_ns = m_start;
        workers[t].measure_end_ns = m_end;
        workers[t].hard_end_ns = hard_end;
        pthread_create(&pthreads[t], NULL, worker_main, &workers[t]);
    }
    for (int t = 0; t < cfg.threads; t++) {
        pthread_join(pthreads[t], NULL);
    }

    uint64_t wall1 = now_ns();
    getrusage(RUSAGE_SELF, &ru1);

    uint64_t total_reqs = 0, total_errs = 0, total_bytes = 0;
    size_t total_lats = 0;
    uint64_t min_first = 0, max_last = 0;
    char error_sample[256] = {0};

    for (int t = 0; t < cfg.threads; t++) {
        total_reqs += workers[t].completed;
        total_errs += workers[t].errors;
        total_bytes += workers[t].bytes_read;
        total_lats += workers[t].lat_len;
        if (workers[t].errors > 0 && error_sample[0] == '\0') {
            snprintf(error_sample, sizeof(error_sample), "%s", workers[t].error_sample);
        }
        if (workers[t].first_done_ns && (min_first == 0 || workers[t].first_done_ns < min_first)) {
            min_first = workers[t].first_done_ns;
        }
        if (workers[t].last_done_ns > max_last) {
            max_last = workers[t].last_done_ns;
        }
    }

    uint64_t *all_lats = total_lats ? malloc(total_lats * sizeof(uint64_t)) : NULL;
    size_t off = 0;
    double lat_sum_us = 0.0;
    for (int t = 0; t < cfg.threads; t++) {
        if (workers[t].lat_len > 0) {
            memcpy(all_lats + off, workers[t].latencies, workers[t].lat_len * sizeof(uint64_t));
            for (size_t k = 0; k < workers[t].lat_len; k++) {
                lat_sum_us += (double)workers[t].latencies[k] / 1000.0;
            }
            off += workers[t].lat_len;
        }
        free(workers[t].latencies);
    }
    if (total_lats > 0) {
        qsort(all_lats, total_lats, sizeof(uint64_t), cmp_u64);
    }

    double measure_sec = (max_last > m_start) ? (double)(max_last - m_start) / 1e9 : cfg.duration_sec;
    double rps = measure_sec > 0.0 ? (double)total_reqs / measure_sec : 0.0;
    double wall_sec = (double)(wall1 - wall0) / 1e9;
    double u_sec = (double)(ru1.ru_utime.tv_sec - ru0.ru_utime.tv_sec) +
                   (double)(ru1.ru_utime.tv_usec - ru0.ru_utime.tv_usec) / 1e6;
    double s_sec = (double)(ru1.ru_stime.tv_sec - ru0.ru_stime.tv_sec) +
                   (double)(ru1.ru_stime.tv_usec - ru0.ru_stime.tv_usec) / 1e6;

    bool ok = (total_errs == 0 && total_reqs > 0);
    printf("{\"ok\":%s,\"requests\":%" PRIu64 ",\"errors\":%" PRIu64 ",\"error_sample\":",
           ok ? "true" : "false", total_reqs, total_errs);
    print_json_escaped(error_sample);
    printf(",\"elapsed_sec\":%.4f,\"rps\":%.2f,\"bytes_read\":%" PRIu64
           ",\"latency_us\":{\"min\":%.2f,\"p50\":%.2f,\"p95\":%.2f,\"p99\":%.2f,\"max\":%.2f,\"mean\":%.2f}"
           ",\"wall_sec\":%.4f,\"cpu_user_sec\":%.4f,\"cpu_sys_sec\":%.4f,\"cpu_pct\":%.2f}\n",
           measure_sec, rps, total_bytes,
           total_lats ? (double)all_lats[0] / 1000.0 : 0.0,
           percentile_us(all_lats, total_lats, 0.50),
           percentile_us(all_lats, total_lats, 0.95),
           percentile_us(all_lats, total_lats, 0.99),
           total_lats ? (double)all_lats[total_lats - 1] / 1000.0 : 0.0,
           total_lats ? lat_sum_us / (double)total_lats : 0.0,
           wall_sec, u_sec, s_sec, wall_sec > 0 ? 100.0 * (u_sec + s_sec) / wall_sec : 0.0);

    free(all_lats);
    free(workers);
    free(pthreads);
    free(cfg.req_buf);
    return ok ? 0 : 1;
}
