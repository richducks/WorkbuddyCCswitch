#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // 桌面端不注册任何额外命令：所有业务能力由同源 /api/* 提供，
    // 与 Web 端共用同一套 CSRF + 服务端 RBAC 边界。
    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
