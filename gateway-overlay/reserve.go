// reserve.go — 账号变频保留方案（空调式滞回消耗）。
// 控制台把每个账号的变频参数写入 ROOT/reserve.json（键=凭据文件名）：
//   floor   最低保留值：剩余积分跌破它即暂停调度（空调降到 21 度停机）；
//   trigger 触发消耗值：积分补回到它才重新承接调度（室温回升到 28 度再启动）。
// 兼容旧格式：纯数字视为 floor=trigger=该值（无滞回，等同旧版静态保留线）。
// 滞回带（floor ≤ remaining < trigger）内维持上一状态，避免在保护线附近反复启停；
// 暂扣状态只保存在内存，网关重启后灰区默认视为未暂扣（宽容恢复）。
// 额度未知（quotaKnown=false）或无限额度时不生效。
package main

import (
	"encoding/json"
	"log"
	"math"
	"os"
	"path/filepath"
	"sync"
)

// 与 main.go 的 statusSnapshotFile 一致：网关工作目录即 ROOT。
const reserveJSONPath = "reserve.json"

// 账号未自定义时的默认变频参数：最低保留 300，触发消耗 1000（滞回）。
const (
	defaultReserveFloor   = 300.0
	defaultReserveTrigger = 1000.0
	// 兼容上游测试对旧常量名的引用；语义为新的最低保留默认值。
	defaultReserve = defaultReserveFloor
)

// reserveRule 单账号变频保留参数。
type reserveRule struct {
	floor   float64 // 最低保留值（跌破即暂扣）
	trigger float64 // 触发消耗值（补回到该值解除暂扣）；生效值不小于 floor
}

type reserveStore struct {
	mu       sync.Mutex
	mtime    int64
	size     int64
	reserves map[string]reserveRule
	blocked  map[string]bool // 变频滞回状态：键=凭据文件名；true=暂扣中
}

var reserveConfig = &reserveStore{mtime: -2, reserves: map[string]reserveRule{}, blocked: map[string]bool{}}

// loadLocked 读取 reserve.json；仅在 mtime/size 变化时重新解析，解析失败沿用上次配置。
func (r *reserveStore) loadLocked() {
	info, err := os.Stat(reserveJSONPath)
	if err != nil {
		if r.mtime != -1 {
			r.mtime, r.size, r.reserves = -1, 0, map[string]reserveRule{}
		}
		return
	}
	mtime, size := info.ModTime().UnixNano(), info.Size()
	if mtime == r.mtime && size == r.size {
		return
	}
	data, err := os.ReadFile(reserveJSONPath)
	if err != nil {
		return
	}
	raw := map[string]json.RawMessage{}
	if err := json.Unmarshal(data, &raw); err != nil {
		log.Printf("[Reserve] 解析 reserve.json 失败：%v（沿用上次配置）", err)
		return
	}
	clean := map[string]reserveRule{}
	for name, value := range raw {
		rule, ok := parseReserveRule(value)
		if !ok {
			continue
		}
		// 保留显式写入的 0（不保留），负数/非法值忽略。
		clean[filepath.Base(name)] = rule
	}
	r.mtime, r.size, r.reserves = mtime, size, clean
}

// parseReserveRule 解析单条配置：兼容旧格式纯数字（floor=trigger，无滞回）；
// 新格式对象缺省 trigger 时视为 floor；trigger 非法或低于 floor 时按 floor 处理。
func parseReserveRule(value json.RawMessage) (reserveRule, bool) {
	var num float64
	if err := json.Unmarshal(value, &num); err == nil {
		if num < 0 || math.IsNaN(num) || math.IsInf(num, 0) {
			return reserveRule{}, false
		}
		return reserveRule{floor: num, trigger: num}, true
	}
	var obj struct {
		Floor   *float64 `json:"floor"`
		Trigger *float64 `json:"trigger"`
	}
	if err := json.Unmarshal(value, &obj); err != nil || obj.Floor == nil {
		return reserveRule{}, false
	}
	floor := *obj.Floor
	if floor < 0 || math.IsNaN(floor) || math.IsInf(floor, 0) {
		return reserveRule{}, false
	}
	trigger := floor
	if t := obj.Trigger; t != nil && !math.IsNaN(*t) && !math.IsInf(*t, 0) && *t > floor {
		trigger = *t
	}
	return reserveRule{floor: floor, trigger: trigger}, true
}

// ruleForLocked 返回账号变频参数（须持有 mu）；未自定义时返回默认值（floor=300，trigger=1000）。
func (r *reserveStore) ruleForLocked(name string) reserveRule {
	r.loadLocked()
	if rule, ok := r.reserves[name]; ok {
		return rule
	}
	return reserveRule{floor: defaultReserveFloor, trigger: defaultReserveTrigger}
}

// reserveFor 返回账号的最低保留值（积分数；未自定义时为 300，显式 0 表示不保留）。
func reserveFor(name string) float64 {
	reserveConfig.mu.Lock()
	defer reserveConfig.mu.Unlock()
	return reserveConfig.ruleForLocked(name).floor
}

// reserveBlocked 判断账号是否处于变频暂扣状态（空调式滞回）：
//   剩余积分跌破最低保留值 → 暂扣；积分补回到触发消耗值 → 解除；
//   滞回带内维持上一状态。额度未知/无限时不生效并清除暂扣状态。
func reserveBlocked(acc *Account) bool {
	if acc == nil || acc.Path == "" {
		return false
	}
	name := filepath.Base(acc.Path)
	reserveConfig.mu.Lock()
	defer reserveConfig.mu.Unlock()
	rule := reserveConfig.ruleForLocked(name)
	if rule.floor <= 0 || acc.QuotaUnlimited || !acc.QuotaKnown {
		delete(reserveConfig.blocked, name)
		return false
	}
	blocked := reserveConfig.blocked[name]
	switch {
	case acc.QuotaRemaining < rule.floor:
		blocked = true
	case acc.QuotaRemaining >= rule.trigger:
		blocked = false
	}
	reserveConfig.blocked[name] = blocked
	return blocked
}
