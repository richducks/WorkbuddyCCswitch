import { defineStore } from 'pinia';
import { ref, watchEffect } from 'vue';

const KEY = 'wb-theme';

function initialDark(): boolean {
  try {
    return localStorage.getItem(KEY) !== 'light';
  } catch {
    // 隐私模式下 localStorage 不可用，保持默认深色。
    return true;
  }
}

export const useThemeStore = defineStore('theme', () => {
  const isDark = ref(initialDark());

  function toggle(): void {
    isDark.value = !isDark.value;
  }

  function useLight(): void {
    isDark.value = false;
  }

  // 同时驱动 CSS Variables（--wb-*）与 <meta color-scheme>；index.html 的内联脚本已在首屏前做好防闪烁。
  watchEffect(() => {
    const value = isDark.value ? 'dark' : 'light';
    document.documentElement.dataset.wbTheme = value;
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.setAttribute('content', value);
    try {
      localStorage.setItem(KEY, value);
    } catch {
      // 忽略写入失败（存储被禁用），主题仍在本会话内有效。
    }
  });

  return { isDark, toggle, useLight };
});
