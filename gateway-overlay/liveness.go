package main

// 账号在线状态留痕：复用成长值周期监控的上游探测结果（每 10 分钟一次真实凭据查询），
// 把探测结论记录为 online / offline / unknown，写入账号快照供控制台展示，
// 让凭据失效早于签到失败被发现。不新增第二套定时器，不新增额外上游请求。

import (
	"errors"
	"sync"
	"time"
)

// errAuthRevoked 表示上游明确返回 401：凭据被吊销/失效，账号离线且只能重新扫码恢复。
var errAuthRevoked = errors.New("凭据已失效（HTTP 401）")

type livenessSnapshot struct {
	State      string `json:"state"` // online=上游可达凭据有效 / offline=凭据失效 / unknown=探测失败
	VerifiedAt int64  `json:"verifiedAt,omitempty"`
	Detail     string `json:"detail,omitempty"`
}

var (
	livenessMu    sync.Mutex
	livenessCache = map[string]livenessSnapshot{}
)

func recordLiveness(key, state, detail string, now time.Time) {
	if key == "" || state == "" {
		return
	}
	livenessMu.Lock()
	livenessCache[key] = livenessSnapshot{State: state, VerifiedAt: now.Unix(), Detail: detail}
	livenessMu.Unlock()
}

// livenessView 返回缓存副本；没有数据（非 CN 账号 / 网关刚启动未探测）返回 nil，前端回退旧逻辑。
func livenessView(key string) *livenessSnapshot {
	if key == "" {
		return nil
	}
	livenessMu.Lock()
	defer livenessMu.Unlock()
	if lv, ok := livenessCache[key]; ok {
		return &lv
	}
	return nil
}
