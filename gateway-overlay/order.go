// order.go — 账号手动序号（控制台拖动排序）。
// 控制台把完整展示顺序写入 ROOT/order.json（键=凭据文件名，值=1 起的序号），
// 网关按 mtime/size 热加载。序号不改变「置顶优先 → 未置顶」的层级，也不覆盖
// expireFirst 的到期最早优先：仅作为同层级、同到期（或到期未知）时的先后依据，
// 让用户可以手动固定消耗顺序（控制台拖动「序号」格生成）。
package main

import (
	"encoding/json"
	"log"
	"os"
	"path/filepath"
	"sync"
)

const (
	orderJSONPath = "order.json"
	// order.json 里没有的账号（如新接入）排在已设置序号的账号之后，
	// 仍按轮询距离兜底；用大基数避免与真实序号（1..N）混淆。
	orderUnknownBase = 1 << 40
)

type orderStore struct {
	mu    sync.Mutex
	mtime int64
	size  int64
	seqs  map[string]int
}

var orderConfig = &orderStore{mtime: -2, seqs: map[string]int{}}

// loadLocked 读取 order.json；仅在 mtime/size 变化时重新解析，解析失败沿用上次配置。
func (o *orderStore) loadLocked() {
	info, err := os.Stat(orderJSONPath)
	if err != nil {
		if o.mtime != -1 {
			o.mtime, o.size, o.seqs = -1, 0, map[string]int{}
		}
		return
	}
	mtime, size := info.ModTime().UnixNano(), info.Size()
	if mtime == o.mtime && size == o.size {
		return
	}
	data, err := os.ReadFile(orderJSONPath)
	if err != nil {
		return
	}
	parsed := map[string]int{}
	if err := json.Unmarshal(data, &parsed); err != nil {
		log.Printf("[序号] 解析 order.json 失败：%v（沿用上次配置）", err)
		return
	}
	clean := map[string]int{}
	for name, seq := range parsed {
		// 仅接受 >=1 的序号；0/负数视为未设置。
		if seq < 1 {
			continue
		}
		clean[filepath.Base(name)] = seq
	}
	o.mtime, o.size, o.seqs = mtime, size, clean
}

// seqFor 返回账号的手动序号；未设置返回 0。
func seqFor(name string) int {
	orderConfig.mu.Lock()
	defer orderConfig.mu.Unlock()
	orderConfig.loadLocked()
	return orderConfig.seqs[name]
}

// orderDistFor 返回调度比较用的顺序键：已设置序号的账号按序号升序消耗；
// 未设置的排在已设置账号之后，并保留轮询距离兜底。
func orderDistFor(name string, rotationDist int) int {
	if seq := seqFor(name); seq > 0 {
		return seq
	}
	return orderUnknownBase + rotationDist
}
