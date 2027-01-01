// One pair of loopback proxies for every arm of the experiment.
// The driver never needs a credential or access to external networks.
package main

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

var (
	validID    = regexp.MustCompile("^[0-9a-f]{32}$")
	masterCode = regexp.MustCompile("130[0-9]{3}")
	out        = json.NewEncoder(os.Stdout)
	mu         sync.Mutex
)

func emit(row map[string]any) {
	mu.Lock()
	defer mu.Unlock()
	if err := out.Encode(row); err != nil {
		panic(err)
	}
}

func proxy(port int) *httputil.ReverseProxy {
	u, _ := url.Parse(fmt.Sprintf("http://127.0.0.1:%d", port))
	return httputil.NewSingleHostReverseProxy(u)
}

func run(masters, targets int, keyed bool, tag string, nodes []string) {
	var requests, creates, other atomic.Uint64
	r, err := os.ReadFile("replica")
	if err != nil {
		panic(err)
	}
	addr := strings.TrimSpace(string(r))
	if net.ParseIP(addr) == nil {
		panic("invalid replica")
	}
	endpoint, _ := url.Parse("http://" + addr + ":8089")
	backends := []*httputil.ReverseProxy{proxy(8089), httputil.NewSingleHostReverseProxy(endpoint)}
	balance := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := r.URL.Path
		if r.Method == "POST" && (p == "/cube/sandbox" || p == "/cube/sandbox/idempotent") {
			k := creates.Add(1) - 1
			index := (k + k/4) % uint64(masters)
			start := time.Now()
			backends[index].ServeHTTP(w, r)
			emit(map[string]any{"event": "dispatch", "master": index, "keyed": p == "/cube/sandbox/idempotent", "has_key": r.Header.Get("Idempotency-Key") != "", "duration_ns": time.Since(start).Nanoseconds()})
			return
		}
		backends[(other.Add(1)-1)%uint64(masters)].ServeHTTP(w, r)
	})
	api := proxy(3100)
	api.ModifyResponse = func(resp *http.Response) error {
		req := resp.Request
		b, err := io.ReadAll(resp.Body)
		resp.Body.Close()
		if err != nil {
			return err
		}
		resp.Body = io.NopCloser(bytes.NewReader(b))
		// Keep the wire body intact. The bench client may negotiate gzip.
		if strings.EqualFold(resp.Header.Get("Content-Encoding"), "gzip") {
			z, err := gzip.NewReader(bytes.NewReader(b))
			if err != nil {
				return err
			}
			defer z.Close()
			b, err = io.ReadAll(io.LimitReader(z, 1<<20))
			if err != nil {
				return err
			}
		}
		sid := strings.TrimPrefix(req.URL.Path, "/sandboxes/")
		if req.Method == "POST" {
			var v struct {
				ID string `json:"sandboxID"`
			}
			json.Unmarshal(b, &v)
			sid = v.ID
		}
		if !validID.MatchString(sid) {
			sid = ""
		}
		row := map[string]any{"event": req.Method, "status": resp.StatusCode, "id": sid, "end_ns": time.Now().UnixNano()}
		if resp.StatusCode >= 400 {
			row["code"] = string(masterCode.Find(b))
		}
		if req.Method == "POST" {
			row["gzip"] = strings.EqualFold(resp.Header.Get("Content-Encoding"), "gzip")
			// Use the incoming request context for measurement metadata only.
			m := req.Context().Value(metaKey{}).(meta)
			row["seq"] = m.Seq
			row["target"] = m.Target
			row["start_ns"] = m.Start
		}
		emit(row)
		return nil
	}
	front := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "POST" && r.URL.Path == "/sandboxes" {
			start := time.Now().UnixNano()
			var body map[string]any
			err := json.NewDecoder(io.LimitReader(r.Body, 65536)).Decode(&body)
			r.Body.Close()
			if err != nil || body["templateID"] == nil {
				http.Error(w, "invalid trial body", 400)
				return
			}
			n := requests.Add(1) - 1
			// Assign equal numbers per target across each pair of ten-request bursts.
			i := int(n % uint64(targets))
			body["distributionScope"] = []string{nodes[i]}
			body["timeout"] = 300
			body["restartPolicy"] = "Never"
			payload, _ := json.Marshal(body)
			r.Body = io.NopCloser(bytes.NewReader(payload))
			r.ContentLength = int64(len(payload))
			r.Header.Del("Content-Length")
			r.Header.Del("Idempotency-Key")
			if keyed {
				r.Header.Set("Idempotency-Key", fmt.Sprintf("cube2655-%s-%d", tag, n))
			}
			t := i
			if os.Getenv("ROTATE") == "1" {
				t = (i + 2) % 4
			}
			r = r.WithContext(context.WithValue(r.Context(), metaKey{}, meta{n, []string{"A", "B", "C", "D"}[t], start}))
		} else if r.Method != "DELETE" || !validID.MatchString(strings.TrimPrefix(r.URL.Path, "/sandboxes/")) {
			http.NotFound(w, r)
			return
		}
		api.ServeHTTP(w, r)
	})
	b, err := net.Listen("tcp4", "127.0.0.1:18088")
	if err != nil {
		panic(err)
	}
	f, err := net.Listen("tcp4", "127.0.0.1:3111")
	if err != nil {
		panic(err)
	}
	go http.Serve(b, balance)
	emit(map[string]any{"event": "ready"})
	if err := http.Serve(f, front); err != nil {
		panic(err)
	}
}

type metaKey struct{}
type meta struct {
	Seq    uint64
	Target string
	Start  int64
}

func main() {
	m, _ := strconv.Atoi(os.Args[1])
	n, _ := strconv.Atoi(os.Args[2])
	b, err := os.ReadFile("targets")
	nodes := strings.Fields(string(b))
	if err != nil || m < 1 || m > 2 || n != 4 || len(nodes) != 4 {
		panic("bad topology")
	}
	if os.Getenv("ROTATE") == "1" {
		nodes = []string{nodes[2], nodes[3], nodes[0], nodes[1]}
	}
	run(m, n, os.Args[3] == "keyed", os.Args[4], nodes)
}
