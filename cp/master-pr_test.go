package cube

import (
	"context"
	"encoding/json"
	"fmt"
	driver "github.com/go-sql-driver/mysql"
	"net"
	"net/http"
	"os"
	"strconv"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/tencentcloud/CubeSandbox/CubeMaster/pkg/base/constants"
	"github.com/tencentcloud/CubeSandbox/CubeMaster/pkg/service/sandbox/createoperation"
	"github.com/tencentcloud/CubeSandbox/CubeMaster/pkg/service/sandbox/types"
	"github.com/tencentcloud/CubeSandbox/CubeMaster/pkg/templatecenter"
	"github.com/tencentcloud/CubeSandbox/pkgs/CubeLog"
	"gorm.io/driver/mysql"
	"gorm.io/gorm"
)

// Only the execution boundary and template lookup are replaced in this test binary.
type delayedRead struct {
	net.Conn
	pause time.Duration
}

func (d delayedRead) Read(b []byte) (int, error) {
	n, e := d.Conn.Read(b)
	if d.pause > 0 && n > 0 {
		time.Sleep(d.pause)
	}
	return n, e
}

func TestControlLoad(t *testing.T) {
	if os.Getenv("RUNNER_ENVIRONMENT") != "github-hosted" {
		t.Fatal("requires ephemeral CI host")
	}
	limit, err := strconv.Atoi(os.Getenv("POOL"))
	if err != nil || limit < 1 || limit > 20 {
		t.Fatal("invalid pool")
	}
	ms, err := strconv.Atoi(os.Getenv("PAUSE_MS"))
	if err != nil || ms < 0 || ms > 5 {
		t.Fatal("invalid delay")
	}
	driver.RegisterDialContext("bench", func(ctx context.Context, addr string) (net.Conn, error) {
		c, e := (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "tcp", "127.0.0.1:13306")
		if e != nil {
			return nil, e
		}
		return delayedRead{c, time.Duration(ms) * time.Millisecond}, nil
	})
	db, err := gorm.Open(mysql.Open("trial:"+os.Getenv("MYSQL_PASSWORD")+"@bench(local)/bench?parseTime=true&charset=utf8mb4&timeout=5s&readTimeout=5s&writeTimeout=5s"), &gorm.Config{})
	if err != nil {
		t.Fatal("database unavailable")
	}
	pool, err := db.DB()
	if err != nil {
		t.Fatal(err)
	}
	pool.SetMaxOpenConns(limit)
	pool.SetMaxIdleConns(limit)
	createOperationDB = func() *gorm.DB { return db }
	var active, peak, creates, entered, withKey, admitFailed, holdMS atomic.Int64
	createSandboxDealCubeboxCreateReqWithTemplateFn = func(ctx context.Context, req *types.CreateCubeSandboxReq) error {
		resolved := templateResolveResultFromContext(ctx)
		resolved.TemplateID = req.Annotations[constants.CubeAnnotationAppSnapshotTemplateID]
		resolved.Kind = templatecenter.TemplateKindTemplate
		return nil
	}
	createSandboxRunFn = func(ctx context.Context, req *types.CreateCubeSandboxReq) *types.CreateCubeSandboxRes {
		id := ""
		if op := createoperation.FromContext(ctx); op != nil {
			if err := op.Dispatch(ctx, "test-node", "127.0.0.1"); err != nil {
				admitFailed.Add(1)
				return &types.CreateCubeSandboxRes{Ret: &types.Ret{RetCode: createoperation.Unavailable, RetMsg: "dispatch error"}}
			}
			id = op.SandboxID()
		}
		if id == "" {
			u := uuid.New()
			id = fmt.Sprintf("%x", u[:])
		}
		creates.Add(1)
		if wait := holdMS.Load(); wait > 0 {
			time.Sleep(time.Duration(wait) * time.Millisecond)
		}
		return &types.CreateCubeSandboxRes{RequestID: req.RequestID, SandboxID: id, Ret: &types.Ret{RetCode: 200}}
	}
	router := gin.New()
	RegisterCubeRoutes(router.Group("/cube"))
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/reset":
			peak.Store(0)
			w.WriteHeader(204)
			return
		case "/stats":
			s := pool.Stats()
			json.NewEncoder(w).Encode(map[string]int64{"peak": peak.Load(), "entered": entered.Load(), "keyed": withKey.Load(), "calls": creates.Load(), "admit_failed": admitFailed.Load(), "waits": s.WaitCount, "wait_ns": int64(s.WaitDuration), "maxidleclosed": s.MaxIdleClosed, "open": int64(s.OpenConnections)})
			return
		case "/hold":
			if r.URL.Query().Get("hot") == "1" {
				holdMS.Store(100)
			} else {
				holdMS.Store(0)
			}
			w.WriteHeader(204)
			return
		}
		a := active.Add(1)
		defer active.Add(-1)
		for {
			p := peak.Load()
			if p >= a || peak.CompareAndSwap(p, a) {
				break
			}
		}
		entered.Add(1)
		if r.Header.Get("Idempotency-Key") != "" {
			withKey.Add(1)
		}
		router.ServeHTTP(w, r.WithContext(CubeLog.WithRequestTrace(r.Context(), &CubeLog.RequestTrace{})))
	})
	t.Fatal(http.ListenAndServe("127.0.0.1:"+os.Getenv("BENCH_PORT"), handler))
}
