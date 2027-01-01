// Loopback-only round robin front end and closed-loop HTTP driver.
package main

import (
	"encoding/csv"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

func num(s string) int {
	n, e := strconv.Atoi(s)
	if e != nil {
		panic(e)
	}
	return n
}
func transport() *http.Transport {
	return &http.Transport{MaxIdleConns: 1024, MaxIdleConnsPerHost: 1024, IdleConnTimeout: time.Minute, DisableCompression: true}
}
func proxy(n int) {
	tr := transport()
	proxies := make([]*httputil.ReverseProxy, n)
	for i := range proxies {
		u, _ := url.Parse(fmt.Sprintf("http://127.0.0.1:%d", 18101+i))
		p := httputil.NewSingleHostReverseProxy(u)
		p.Transport = tr
		proxies[i] = p
	}
	var calls atomic.Uint64
	h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/probe" {
			w.WriteHeader(200)
			return
		}
		proxies[(calls.Add(1)-1)%uint64(n)].ServeHTTP(w, r)
	})
	panic(http.ListenAndServe("127.0.0.1:18100", h))
}

type reply struct {
	ID   string `json:"sandboxID"`
	Code string `json:"error_code"`
}
type obs struct {
	idx, group, status int
	ns                 int64
	id, err            string
}

func (v obs) row() []string {
	return []string{strconv.Itoa(v.idx), strconv.Itoa(v.group), strconv.Itoa(v.status), strconv.FormatInt(v.ns, 10), v.id, v.err}
}
func main() {
	args := os.Args[1:]
	if args[0] == "proxy" {
		proxy(num(args[1]))
		return
	}
	mode := args[0]
	concurrency, total := num(args[1]), num(args[2])
	prefix := args[3]
	c := &http.Client{Transport: transport(), Timeout: 20 * time.Second}
	credential := "Bearer " + os.Getenv("CUBE_API_KEY")
	call := func(i, g int, key string) obs {
		v := obs{idx: i, group: g}
		body := "{\"templateID\":\"base\",\"timeout\":300}"
		req, _ := http.NewRequest("POST", "http://127.0.0.1:18000/sandboxes", strings.NewReader(body))
		req.Header.Set("Authorization", credential)
		req.Header.Set("Content-Type", "application/json")
		if mode != "plain" {
			req.Header.Set("Idempotency-Key", key)
		}
		begin := time.Now()
		resp, e := c.Do(req)
		if e != nil {
			v.ns = time.Since(begin).Nanoseconds()
			v.err = "transport"
			return v
		}
		b, e := io.ReadAll(resp.Body)
		resp.Body.Close()
		v.ns = time.Since(begin).Nanoseconds()
		v.status = resp.StatusCode
		var data reply
		if e != nil || json.Unmarshal(b, &data) != nil {
			v.err = "decode"
		} else {
			v.id = data.ID
			v.err = data.Code
		}
		return v
	}
	rows := make([]obs, total)
	var retries []obs
	var wg sync.WaitGroup
	// Open HTTP connections before the timed phase. These probes never create anything.
	for i := 0; i < concurrency; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			res, err := c.Get("http://127.0.0.1:18000/health")
			if err == nil {
				io.Copy(io.Discard, res.Body)
				res.Body.Close()
			}
		}()
	}
	wg.Wait()
	var begin time.Time
	if mode == "hot" {
		if total%concurrency != 0 {
			panic("incomplete burst")
		}
		begin = time.Now()
		for g := 0; g < total/concurrency; g++ {
			key := fmt.Sprintf("%s-%d", prefix, g)
			start := make(chan struct{})
			for j := 0; j < concurrency; j++ {
				wg.Add(1)
				go func(i, group int) { defer wg.Done(); <-start; rows[i] = call(i, group, key) }(g*concurrency+j, g)
			}
			close(start)
			wg.Wait()
			retries = append(retries, call(-1, g, key))
		}
	} else {
		start := make(chan struct{})
		var next atomic.Int64
		for j := 0; j < concurrency; j++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				<-start
				for {
					i := int(next.Add(1)) - 1
					if i >= total {
						return
					}
					rows[i] = call(i, i, fmt.Sprintf("%s-%d", prefix, i))
				}
			}()
		}
		begin = time.Now()
		close(start)
		wg.Wait()
	}
	elapsed := time.Since(begin).Nanoseconds()
	out, err := os.Create(args[4])
	if err != nil {
		panic(err)
	}
	w := csv.NewWriter(out)
	w.Write([]string{"seq", "intent", "http", "ns", "id", "error"})
	for _, v := range rows {
		w.Write(v.row())
	}
	for _, v := range retries {
		w.Write(v.row())
	}
	w.Flush()
	if w.Error() != nil {
		panic(w.Error())
	}
	out.Close()
	fmt.Println(elapsed)
}
