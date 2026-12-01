package main

import (
	"os"
	"testing"
)

func TestOrderDistForHotReload(t *testing.T) {
	defer os.Remove("order.json")
	if got := orderDistFor("a.json", 3); got != orderUnknownBase+3 {
		t.Fatalf("未设置序号应按轮询距离兜底，得到 %d", got)
	}
	if err := os.WriteFile("order.json", []byte(`{"a.json": 2, "b.json": 1, "c.json": 0, "d.json": -1}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := orderDistFor("a.json", 9); got != 2 {
		t.Fatalf("a.json 序号应为 2，得到 %d", got)
	}
	if got := orderDistFor("b.json", 9); got != 1 {
		t.Fatalf("b.json 序号应为 1，得到 %d", got)
	}
	if got := orderDistFor("c.json", 4); got != orderUnknownBase+4 {
		t.Fatalf("0 应视为未设置，得到 %d", got)
	}
	if got := orderDistFor("d.json", 4); got != orderUnknownBase+4 {
		t.Fatalf("负数应视为未设置，得到 %d", got)
	}
	// 已设置序号的账号始终排在未设置账号之前，序号小者更先。
	if orderDistFor("b.json", 0) >= orderDistFor("e.json", 0) {
		t.Fatal("已设置序号的账号应排在未设置账号之前")
	}
	if orderDistFor("b.json", 0) >= orderDistFor("a.json", 0) {
		t.Fatal("序号小的账号应排在序号大的账号之前")
	}
	if err := os.WriteFile("order.json", []byte("not json"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := orderDistFor("a.json", 7); got != 2 {
		t.Fatalf("解析失败应沿用上次配置，得到 %d", got)
	}
}
