#pragma once

#include <algorithm>
#include <cstdlib>
#include <fstream>
#include <string>

// Âm lượng trong giong_noi.conf: am_luong (0..100) cho mọi âm thanh, am_luong_canh_bao (50..100) cho cảnh báo. Đọc lại trước mỗi lần phát, ở luồng
// loa chứ không ở luồng điều khiển. Không có file hoặc giá trị sai thì dùng mức của file yaml (0..1).
inline int SharedVolumePercent(float fallback01, bool warning = false, const std::string& path = "/etc/hb/giong_noi.conf") {
    int percent = static_cast<int>(std::clamp(fallback01, 0.0f, 1.0f) * 100.0f + 0.5f);
    std::ifstream file(path);
    std::string line;
    while (std::getline(file, line)) {
        line = line.substr(0, line.find('#'));
        const size_t equals = line.find('=');
        if (equals == std::string::npos) continue;
        const auto trim = [](std::string text) {
            const char* blank = " \t\r\"'";
            const size_t first = text.find_first_not_of(blank);
            return first == std::string::npos ? std::string() : text.substr(first, text.find_last_not_of(blank) - first + 1);
        };
        if (trim(line.substr(0, equals)) != (warning ? "am_luong_canh_bao" : "am_luong")) continue;
        const std::string value = trim(line.substr(equals + 1));
        const bool digits = !value.empty() && value.size() <= 3 && value.find_first_not_of("0123456789") == std::string::npos;
        const int given = digits ? std::atoi(value.c_str()) : -1;
        percent = given >= (warning ? 50 : 0) && given <= 100 ? given : 100;  // trống hoặc sai: mặc định của file, 100
    }
    return percent;
}
