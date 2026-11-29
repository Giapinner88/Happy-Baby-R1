#pragma once
// Phân xử hai stream thân trên H4 trong một tick LOCOMOTION.
//
// Hai nguồn, hai cổng loopback riêng, cùng gói UTL1 + bắt tay H4 (STOP rồi enable):
//   - Quest (teleop_udp_port): cần START bật và cò deadman Quest.
//   - Trợ lý tìm vật (assist_udp_port, r1-p5-agent): chỉ cần đang có tác vụ.
// Thứ tự ưu tiên: Quest > trợ lý > gesture. Bên được ưu tiên chỉ nhận quyền khi
// bên kia đã thu tay xong (weight == 0) và gesture đã Idle, nên handover luôn đi
// qua retract có giới hạn của TeleopReceiver/ArmGesturePlayer, không nhảy target.
// Trước đây cả hai cùng gửi vào teleop_udp_port; receiver không phân biệt nguồn
// và sidecar Quest gửi STOP liên tục khi rảnh, nên hai luồng chèn nhau.

struct UpperBodyStreamInput {
    bool  quest_authorized  = false;  // START bật + H4 authorized trên cổng Quest
    bool  assist_authorized = false;  // assist_enabled + H4 authorized trên cổng trợ lý
    bool  allowed           = false;  // LOCOMOTION ổn định, không chuyển trạng thái, R3 sống
    bool  gesture_idle      = false;
    float quest_weight      = 0.0f;   // weight tay hiện tại của từng receiver
    float assist_weight     = 0.0f;
};

struct UpperBodyStreamGrant {
    bool quest  = false;
    bool assist = false;
};

inline UpperBodyStreamGrant ArbitrateUpperBodyStreams(const UpperBodyStreamInput& in) {
    const bool common = in.allowed && in.gesture_idle;
    const bool assist_wanted = in.assist_authorized && !in.quest_authorized;
    UpperBodyStreamGrant g;
    g.quest  = common && in.quest_authorized && in.assist_weight <= 0.0f;
    g.assist = common && assist_wanted && in.quest_weight <= 0.0f;
    return g;
}
