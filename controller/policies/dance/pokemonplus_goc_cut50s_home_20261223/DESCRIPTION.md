Pokémon Plus GOC — dừng ở đoạn đánh trống và về HOME

Giữ nguyên policy và checkpoint model_14500.pt của gói pokemonplus_goc_no_spin_no_lean_12288env_friction08to15_ckpt14500_20261027. Không train lại. Reference runtime giữ 2513 frame đầu (50,26 giây), bỏ phần nhảy sau đó, nối về HOME 1,5 giây và giữ yên 0,5 giây. NPZ mới: 2613 frame, 50 Hz, 52,26 giây.

Audio cắt còn 52,1 giây và nhỏ dần trong 3,5 giây cuối. env.yaml ghi cấu hình train gốc. Đã chạy hết bài trong MuJoCo với run_r1. Chưa nghiệm thu trên robot thật. Chi tiết ở motion_edit.json.
