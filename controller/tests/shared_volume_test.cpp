#include "audio/SharedVolume.hpp"

#include <cstdio>
#include <fstream>

int main() {
    const std::string path = "shared_volume_test.conf";
    const auto with = [&](const char* text) {
        std::ofstream(path) << text;
        return SharedVolumePercent(0.7f, false, path);
    };
    std::remove(path.c_str());
    bool ok = SharedVolumePercent(0.7f, false, path) == 70 && SharedVolumePercent(1.5f, false, path) == 100;
    ok = ok && with("# am_luong = 5\ntoc_do = 1.0\n") == 70;
    ok = ok && with("am_luong = 80      # 0 đến 100\r\n") == 80 && with("am_luong=0\n") == 0;
    ok = ok && with("am_luong = \n") == 100 && with("am_luong = 900\n") == 100 && with("am_luong = abc\n") == 100;
    ok = ok && with("am_luong = 30\nam_luong = 40\n") == 40;
    const auto warning = [&](const char* text) {
        std::ofstream(path) << text;
        return SharedVolumePercent(1.0f, true, path);
    };
    ok = ok && warning("am_luong = 0\nam_luong_canh_bao = 90\n") == 90 && warning("am_luong = 20\n") == 100;
    ok = ok && warning("am_luong_canh_bao = 0\n") == 100 && warning("am_luong_canh_bao = 50\n") == 50;
    ok = ok && with("am_luong_canh_bao = 90\nam_luong = 20\n") == 20;
    std::remove(path.c_str());
    std::puts(ok ? "PASS" : "FAIL");
    return ok ? 0 : 1;
}
