// 发布版不弹黑色控制台窗口（Windows），不要删
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    lectio_lib::run();
}
