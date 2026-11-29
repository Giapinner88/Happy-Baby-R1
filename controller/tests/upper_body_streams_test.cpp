// Hai stream thân trên H4 trên hai cổng loopback riêng (Quest, trợ lý tìm vật) và
// phân xử Quest > trợ lý > gesture. Không có tick nào cả hai cùng có weight tay > 0.
#include <arpa/inet.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <thread>

#include "app/UpperBodyArbitration.hpp"
#include "input/TeleopReceiver.hpp"

namespace {

void Require(bool condition, const char* expression, int line) {
    if (!condition) {
        std::cerr << "Requirement failed at line " << line << ": " << expression << "\n";
        std::abort();
    }
}
#define REQUIRE(condition) Require(static_cast<bool>(condition), #condition, __LINE__)

int FreeLoopbackPort() {
    const int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) return -1;
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) { close(fd); return -1; }
    socklen_t size = sizeof(addr);
    getsockname(fd, reinterpret_cast<sockaddr*>(&addr), &size);
    const int port = ntohs(addr.sin_port);
    close(fd);
    return port;
}

TeleopReceiver::Packet H4(uint32_t seq, bool enable, float arm = 0.3f) {
    TeleopReceiver::Packet p{};
    p.magic = TeleopReceiver::kMagic;
    p.seq = seq;
    p.enable = enable ? 1 : 0;
    p.arm_valid = enable ? 1 : 0;
    p.head_valid = enable ? 1 : 0;
    p.pad = 1;  // H4 explicit deadman provenance
    for (float& q : p.arm_q) q = arm;
    return p;
}

void Send(int fd, int port, const TeleopReceiver::Packet& p) {
    sockaddr_in dst{};
    dst.sin_family = AF_INET;
    dst.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    dst.sin_port = htons(static_cast<uint16_t>(port));
    if (sendto(fd, &p, sizeof(p), 0, reinterpret_cast<sockaddr*>(&dst), sizeof(dst)) !=
        static_cast<ssize_t>(sizeof(p)))
        std::abort();
}

void Settle() { std::this_thread::sleep_for(std::chrono::milliseconds(5)); }

void ArbitrationTable() {
    UpperBodyStreamInput in;
    in.allowed = true;
    in.gesture_idle = true;

    in.assist_authorized = true;                       // chỉ trợ lý: được cấp, không cần START
    auto g = ArbitrateUpperBodyStreams(in);
    REQUIRE(g.assist && !g.quest);

    in.quest_authorized = true;                        // Quest chen vào khi trợ lý còn giữ tay
    in.assist_weight = 0.5f;
    g = ArbitrateUpperBodyStreams(in);
    REQUIRE(!g.assist && !g.quest);                    // trợ lý thu tay, Quest chờ

    in.assist_weight = 0.0f;                           // trợ lý đã thu xong
    g = ArbitrateUpperBodyStreams(in);
    REQUIRE(g.quest && !g.assist);

    in.quest_authorized = false;                       // nhả cò Quest, trợ lý chờ Quest thu tay
    in.quest_weight = 0.4f;
    g = ArbitrateUpperBodyStreams(in);
    REQUIRE(!g.quest && !g.assist);
    in.quest_weight = 0.0f;
    g = ArbitrateUpperBodyStreams(in);
    REQUIRE(g.assist);

    in.gesture_idle = false;                           // gesture đang phát/thu
    REQUIRE(!ArbitrateUpperBodyStreams(in).assist);
    in.gesture_idle = true;
    in.allowed = false;                                // rời LOCOMOTION / nghiêng / mất R3
    g = ArbitrateUpperBodyStreams(in);
    REQUIRE(!g.assist && !g.quest);
}

void TwoPortsPreemption() {
    const int quest_port = FreeLoopbackPort();
    const int assist_port = FreeLoopbackPort();
    REQUIRE(quest_port > 0 && assist_port > 0 && quest_port != assist_port);
    std::array<float, TeleopReceiver::kNumArm> def{};
    TeleopReceiver quest, assist;
    assist.SetName("Assist");
    quest.Init(def, true, quest_port, 300.0f, 0.05f, 0.05f, 8.0f, 0.65f, 0.64f);
    assist.Init(def, true, assist_port, 300.0f, 0.05f, 0.05f, 8.0f, 0.65f, 0.64f);
    const int tx = socket(AF_INET, SOCK_DGRAM, 0);
    REQUIRE(tx >= 0);

    uint32_t qseq = 1000000, aseq = 1;  // seq độc lập: không còn so sánh chéo
    Send(tx, quest_port, H4(qseq++, false));           // Quest rảnh: STOP liên tục
    Send(tx, assist_port, H4(aseq++, false));          // trợ lý: STOP rồi enable
    Send(tx, assist_port, H4(aseq++, true));
    Settle();
    REQUIRE(!quest.H4Authorized());
    REQUIRE(assist.H4Authorized());

    const float dt = 0.01f;
    bool quest_trigger = false;
    bool saw_assist_full = false, saw_quest_active = false;
    for (int tick = 0; tick < 60; ++tick) {
        if (tick == 20) quest_trigger = true;          // người vận hành bóp cò Quest
        Send(tx, quest_port, H4(qseq++, quest_trigger, 0.6f));
        Send(tx, assist_port, H4(aseq++, true, 0.3f));
        Settle();
        const auto g = ArbitrateUpperBodyStreams(
            {/*START bật*/ quest.H4Authorized(), assist.H4Authorized(), true, true,
             quest.Weight(), assist.Weight()});
        quest.Update(dt, g.quest, true);
        assist.Update(dt, g.assist, true);
        REQUIRE(!(quest.Weight() > 0.0f && assist.Weight() > 0.0f));
        if (tick < 20 && assist.Weight() >= 1.0f) saw_assist_full = true;
        if (quest.Active()) saw_quest_active = true;
    }
    REQUIRE(saw_assist_full);                          // trợ lý điều khiển được khi Quest rảnh
    REQUIRE(saw_quest_active);                         // Quest giành lại được tay
    REQUIRE(assist.Weight() == 0.0f);
    REQUIRE(quest.ArmTarget()[0] > 0.5f);              // target là của Quest, không lẫn trợ lý

    close(tx);
    quest.Stop();
    assist.Stop();
}

}  // namespace

int main() {
    ArbitrationTable();
    TwoPortsPreemption();
    std::cout << "upper_body_streams_test OK\n";
    return 0;
}
