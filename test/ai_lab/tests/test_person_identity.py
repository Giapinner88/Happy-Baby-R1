"""Wave 4B tests: Persistent Person Identity covering ID01-ID16 through Dispatcher.answer().
All data, names, and embedding vectors are 100% synthetic (no real photos or biometrics)."""
import asyncio
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid import knowledge as kb  # noqa: E402
from hybrid.person_identity import FaceSample, PersonStore  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402

VEC_MINH = [0.9, 0.1, 0.0, 0.0]
VEC_MINH_SESSION2 = [0.88, 0.15, 0.02, 0.0]
VEC_AN = [0.0, 0.9, 0.1, 0.0]
VEC_AN_SESSION2 = [0.05, 0.89, 0.12, 0.0]
VEC_STRANGER = [0.0, 0.0, 0.95, 0.05]
VEC_CLOSE_MINH = [0.89, 0.12, 0.0, 0.0]


def _world(store, face_fn, *, llm=None, timeout_s=0.30):
    return World(
        sees=[],
        v3_llm=llm or (lambda *a, **kw: "social"),
        prefer=lambda g: "local",
        person_store=store,
        face_capture=face_fn,
        face_lookup_timeout_s=timeout_s,
    )


def test_id01_admin_import_idempotent_restart_greet(tmp_path):
    sp = tmp_path / "profiles.json"
    store = PersonStore(sp)
    s1 = FaceSample(faces=1, quality=0.9, vector=VEC_MINH)
    r1 = store.import_admin(admin_id="adm-minh", display_name="Minh", call_name="anh Minh", samples=[s1])
    r2 = store.import_admin(admin_id="adm-minh", display_name="Minh", call_name="anh Minh", samples=[s1])
    assert r1["status"] == "created" and r2["status"] == "unchanged"
    assert len(store.active_profiles()) == 1

    # Simulate restart by reloading fresh PersonStore from disk
    restarted = PersonStore(sp)
    w = _world(restarted, lambda p: FaceSample(faces=1, quality=0.9, vector=VEC_MINH_SESSION2))
    rep = w.ask("Chào R1")
    assert "anh Minh" in rep.said[0]
    assert rep.trace["face_calls"] == 1


def test_id02_self_enroll_restart_and_recognize_new_session(tmp_path):
    sp = tmp_path / "profiles.json"
    store = PersonStore(sp)
    calls = []

    def cap(purpose):
        calls.append(purpose)
        return FaceSample(faces=1, quality=0.9, vector=VEC_AN)

    w = _world(store, cap)
    r1 = w.ask("Mình là An, nhớ tên mình nhé.")
    assert "An" in r1.said[0] and "lần" in r1.said[0]  # it says what the look is for
    assert not calls  # Must NOT capture before consent!

    r2 = w.ask("Ừ, được.")
    assert r2.why == "identity_enrolled" and "An" in r2.said[0] and "lưu" not in r2.said[0]
    assert calls == ["enroll"]

    # Restart completely new Dispatcher + PersonStore (no chat history!)
    restarted = PersonStore(sp)
    w2 = _world(restarted, lambda p: FaceSample(faces=1, quality=0.9, vector=VEC_AN_SESSION2))
    r3 = w2.ask("Chào R1")
    assert "An" in r3.said[0]


def test_id03_session_only_creates_no_profile(tmp_path):
    sp = tmp_path / "profiles.json"
    store = PersonStore(sp)
    calls = []
    w = _world(store, lambda p: calls.append(p) or FaceSample(vector=VEC_AN))
    w.ask("Mình tên An")
    assert w.memory_name() == "An"
    r2 = w.ask("Nhớ tên anh thôi, đừng chụp")
    assert "không chụp" in r2.said[0].lower() or "trong lúc mình trò chuyện" in r2.said[0].lower()
    assert not calls and not store.active_profiles()
    w.d.new_person()
    assert w.memory_name() is None


def test_id04_missing_name_then_self_correction_creates_one_profile(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    w = _world(store, lambda p: FaceSample(faces=1, quality=0.9, vector=VEC_AN))
    r1 = w.ask("Nhớ tên mình nhé")
    assert "gọi là gì" in r1.said[0].lower()
    r2 = w.ask("An")
    assert "An" in r2.said[0] and r2.why == "identity_ask_consent"
    r3 = w.ask("Mình là An, à nhầm, Ân")
    assert "Ân" in r3.said[0] and r3.why == "identity_confirm_rename"
    r4 = w.ask("Đồng ý")
    assert "Ân" in r4.said[0] and r4.why == "identity_enrolled"
    assert len(store.active_profiles()) == 1
    assert store.active_profiles()[0].display_name == "Ân"


def test_id05_decline_new_person_and_topic_switch_cancel_pending(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    calls = []
    w = _world(store, lambda p: calls.append(p) or FaceSample(vector=VEC_AN))
    w.ask("Mình là An, nhớ tên mình nhé.")
    w.ask("Không, đừng chụp")
    assert w.d.v3_state.pending_enrollment is None and not calls

    w.ask("Mình là Bình, nhớ tên mình nhé.")
    w.d.new_person()
    assert w.d.v3_state.pending_enrollment is None and w.memory_name() is None

    w.ask("Mình là Chi, nhớ tên mình nhé.")
    w.ask("18 cộng 12 bằng mấy?")
    assert w.d.v3_state.pending_enrollment is None and not calls


def test_id06_third_party_and_multi_face_refused(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    calls = []
    w = _world(store, lambda p: calls.append(p) or FaceSample(faces=2, quality=0.9, vector=VEC_AN))
    r_tp = w.ask("Đây là bạn An, nhớ mặt bạn ấy đi")
    assert "chính người đó" in r_tp.said[0].lower() and not calls

    w.ask("Mình là An, nhớ tên mình nhé.")
    r_multi = w.ask("Ừ")
    assert "nhiều người" in r_multi.said[0].lower() and r_multi.why == "identity_enroll_failed" and not store.active_profiles()

    w2 = _world(store, lambda p: FaceSample(faces=1, quality=0.9, vector=VEC_AN, speaker_confirmed_single=False))
    w2.ask("Mình là An, nhớ tên mình nhé.")
    r_other = w2.ask("Ừ")
    assert r_other.why == "identity_enroll_failed"
    assert not store.active_profiles()


def test_id07_blurry_camera_error_and_write_error_never_claim_saved(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    w_blur = _world(store, lambda p: FaceSample(faces=1, quality=0.2, vector=VEC_AN))
    w_blur.ask("Mình là An, nhớ tên mình nhé.")
    rb = w_blur.ask("Ừ")
    assert rb.why == "identity_enroll_failed" and "chưa" in rb.said[0].lower() and w_blur.memory_name() == "An"

    w_err = _world(store, lambda p: FaceSample(error="camera_error"))
    w_err.ask("Mình là An, nhớ tên mình nhé.")
    re_ = w_err.ask("Ừ")
    assert re_.why == "identity_enroll_failed" and "chưa" in re_.said[0].lower() and w_err.memory_name() == "An"

    store._inject_write_error = True
    w_disk = _world(store, lambda p: FaceSample(faces=1, quality=0.9, vector=VEC_AN))
    w_disk.ask("Mình là An, nhớ tên mình nhé.")
    rd = w_disk.ask("Ừ")
    assert rd.why == "identity_enroll_failed" and "chưa" in rd.said[0].lower() and not store.active_profiles()


def test_id08_request_id_dedup_prevents_duplicate_profiles(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    s = FaceSample(faces=1, quality=0.9, vector=VEC_AN)
    r1 = store.enroll_self(request_id="req-123", display_name="An", sample=s)
    r2 = store.enroll_self(request_id="req-123", display_name="An", sample=s)
    assert r1["status"] == "created" and r2["status"] == "duplicate_request"
    assert r1["person_id"] == r2["person_id"]
    assert len(store.active_profiles()) == 1


def test_id09_stranger_duplicate_names_and_ambiguous_margin_greet_generic(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    store.import_admin(admin_id="a1", display_name="Minh", call_name="anh Minh", samples=[FaceSample(vector=VEC_MINH)])
    # Stranger -> generic greeting, no enrollment
    w_s = _world(store, lambda p: FaceSample(vector=VEC_STRANGER))
    assert w_s.ask("Chào R1").said[0] == "Chào bạn!"
    assert len(store.active_profiles()) == 1

    # Second distinct person with same name "Minh" gets separate ID
    r_dup_name = store.import_admin(admin_id="a2", display_name="Minh", call_name="em Minh", samples=[FaceSample(vector=VEC_AN)])
    assert r_dup_name["status"] == "created"
    assert len(store.active_profiles()) == 2

    # Two close candidates inside margin -> ambiguous -> generic greeting!
    store2 = PersonStore(tmp_path / "p2.json", margin_threshold=0.10)
    store2.profiles["p1"] = store2.profiles.get("p1")
    store2.profiles.clear()
    from hybrid.person_identity import Profile
    store2.profiles["p1"] = Profile("p1", "Minh A", "Minh A", "admin", templates=[{"vector": [1.0, 0.0], "quality": 0.9, "encoder_version": "sface-v1"}])
    store2.profiles["p2"] = Profile("p2", "Minh B", "Minh B", "admin", templates=[{"vector": [0.99, 0.14], "quality": 0.9, "encoder_version": "sface-v1"}])
    w_amb = _world(store2, lambda p: FaceSample(vector=[0.995, 0.07]))
    assert w_amb.ask("Chào R1").said[0] == "Chào bạn!"


def test_id10_non_greeting_never_calls_face_matcher(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    store.import_admin(admin_id="a1", display_name="Minh", call_name="anh Minh", samples=[FaceSample(vector=VEC_MINH)])
    calls = []
    w = _world(store, lambda p: calls.append(p) or FaceSample(vector=VEC_MINH), llm=lambda *a, **kw: "vision")
    w.ask("18 cộng 12 bằng mấy?")
    w.ask("R1 ơi!")  # wait — fast_social_act returns "greet" for R1 ơi? Check non-greeting
    calls.clear()
    w.ask("12 nhân 3 bằng mấy?")
    w.ask("Có mấy người trước mặt bạn?")
    assert not calls


def test_id11_greeting_with_question_and_late_face_timeout(tmp_path):
    import json
    ev_dir = tmp_path / "events"
    ev_dir.mkdir()
    (ev_dir / "gio-lua.json").write_text(json.dumps({
        "id": "gio-lua", "version": 1, "status": "approved",
        "name": "Ngày hội Gió Lụa", "aliases": ["Gió Lụa"],
        "starts": "2030-05-01T09:00:00+07:00", "ends": "2030-09-30T22:00:00+07:00",
        "facts": [{"key": "time", "topic": "time", "questions": ["Mở cửa mấy giờ?"], "text": "Gió Lụa mở cửa lúc 8 giờ sáng.", "source": "s"}],
    }, ensure_ascii=False), encoding="utf-8")
    lib = kb.Library(events=(ev_dir,))
    store = PersonStore(tmp_path / "profiles.json")
    store.import_admin(admin_id="a1", display_name="Minh", call_name="anh Minh", samples=[FaceSample(vector=VEC_MINH)])

    async def slow_face(purpose):
        await asyncio.sleep(0.5)
        return FaceSample(vector=VEC_MINH)

    w = _world(store, slow_face, timeout_s=0.05)
    k = kb.Knowledge(lib, w.ledger, lambda: max(e.starts for e in lib.events.values()) + 3600)
    k.activate(["gio-lua"])
    w.d.knowledge = k
    rep = w.ask("Chào R1, Gió Lụa mở cửa mấy giờ?")
    assert any("8 giờ sáng" in s for s in rep.said)
    assert rep.trace.get("face_timeout") is True
    assert w.d.v3_state.person_link is None


def test_id12_deny_forget_and_verified_delete_after_restart(tmp_path):
    sp = tmp_path / "profiles.json"
    store = PersonStore(sp)
    res = store.import_admin(admin_id="a1", display_name="Minh", call_name="anh Minh", samples=[FaceSample(vector=VEC_MINH)])
    pid = res["person_id"]
    w = _world(store, lambda p: FaceSample(vector=VEC_MINH))
    w.ask("Chào R1")
    assert w.d.v3_state.person_link is not None

    # Deny wrong recognition -> unlinks immediately, doesn't delete profile
    r_deny = w.ask("Mình không phải Minh")
    assert w.d.v3_state.person_link is None
    assert store.get(pid) is not None

    # Unverified delete rejected
    assert store.delete_profile(pid, verified=False)["status"] == "verification_required"
    assert store.delete_profile(pid, verified=True)["status"] == "deleted"

    # Restart -> must NOT recognize Minh
    restarted = PersonStore(sp)
    w2 = _world(restarted, lambda p: FaceSample(vector=VEC_MINH))
    r_after = w2.ask("Chào R1")
    assert "minh" not in r_after.said[0].lower() and "chào" in r_after.said[0].lower() and r_after.trace.get("face_calls", 0) == 0


def test_id13_child_enroll_requires_guardian_confirmation(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    calls = []
    w = _world(store, lambda p: calls.append(p) or FaceSample(vector=VEC_AN))
    r = w.ask("Con tên là Bo, nhớ tên con nhé")
    assert "người giám hộ" in r.said[0].lower() and "Bo" in r.said[0]
    assert not calls and not store.active_profiles() and w.memory_name() == "Bo"


def test_id14_near_duplicate_face_different_name_queued_for_admin_review(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    store.import_admin(admin_id="a1", display_name="Minh", call_name="anh Minh", samples=[FaceSample(vector=VEC_MINH)])
    w = _world(store, lambda p: FaceSample(faces=1, quality=0.9, vector=VEC_CLOSE_MINH))
    w.ask("Mình là Nam, nhớ tên mình nhé.")
    r = w.ask("Ừ")
    assert "tên khác" in r.said[0].lower() and "quản trị" in r.said[0].lower()
    assert len(store.active_profiles()) == 1
    assert len(store.pending_admin_reviews) == 1


def test_id15_explicit_full_consent_enrolls_directly(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    calls = []
    w = _world(store, lambda p: calls.append(p) or FaceSample(faces=1, quality=0.9, vector=VEC_AN))
    r = w.ask("Mình là An, chụp và lưu đặc trưng mặt mình để lần sau nhận ra nhé")
    assert r.why == "identity_enrolled" and "An" in r.said[0]
    assert calls == ["enroll"]
    assert len(store.active_profiles()) == 1


def test_id16_explicit_recognition_check_no_extra_greeting_no_save(tmp_path):
    store = PersonStore(tmp_path / "profiles.json")
    store.import_admin(admin_id="a1", display_name="Minh", call_name="anh Minh", samples=[FaceSample(vector=VEC_MINH)])
    calls = []
    w = _world(store, lambda p: calls.append(p) or FaceSample(vector=VEC_MINH_SESSION2))
    r = w.ask("R1 còn nhận ra mình không?")
    assert "anh Minh" in r.said[0] and "chào" not in r.said[0].lower()
    assert calls == ["lookup"]
    assert len(store.active_profiles()[0].templates) == 1  # No extra sample saved!


def test_greeting_with_interjection_and_short_check_rec():
    from hb_voice.kb002 import person_identity, v3
    for text in ("Ồ, xin chào robot.", "Ồ, chào robot nhé.", "Ờ, xin chào bạn.", "Ừm, chào robot nha"):
        assert v3.fast_social_act(text) == "greet", text
    for text in ("Bạn biết mình không?", "À, xin chào robot, bạn biết mình không?", "Bạn biết anh không?"):
        intent, _ = person_identity.classify_identity_intent(text)
        assert intent == "check_recognition", text


def test_llm_classified_greeting_and_compound_greet_call_face_lookup(tmp_path):
    from hb_voice import local_talk
    from hb_voice.kb002 import v3

    store = PersonStore(tmp_path / "people.json", match_threshold=0.65, margin_threshold=0.10)
    store.import_admin(
        admin_id="k1",
        display_name="Khánh",
        call_name="anh Khánh",
        samples=[FaceSample(faces=1, quality=0.9, vector=VEC_MINH)],
    )

    calls = []
    async def cap(purpose):
        calls.append(purpose)
        return FaceSample(faces=1, quality=0.92, vector=VEC_MINH_SESSION2)

    w = _world(store, cap)
    orig_dom, orig_soc = v3.classify_domain, v3.classify_social
    try:
        v3.classify_domain = lambda *a, **kw: "social"
        v3.classify_social = lambda *a, **kw: "greet"
        r = w.ask("Chúc ngày mới tốt lành nha người bạn sắt!")
    finally:
        v3.classify_domain, v3.classify_social = orig_dom, orig_soc
    assert calls == ["lookup"]
    assert "anh Khánh" in r.said[0]

    # Compound greeting + chat falling through to LLM also populates person_link via lookup
    calls.clear()
    w2 = _world(store, cap, llm=lambda *a, **kw: "Chào anh Khánh, hôm nay mình rất vui!")
    orig_dom, orig_soc = v3.classify_domain, v3.classify_social
    try:
        v3.classify_domain = lambda *a, **kw: "social"
        v3.classify_social = lambda *a, **kw: "chat"
        w2.ask("Xin chào robot, hôm nay thời tiết tuyệt quá!")
    finally:
        v3.classify_domain, v3.classify_social = orig_dom, orig_soc
    assert calls == ["lookup"]
    assert w2.d.v3_state.person_link is not None
    assert w2.d.v3_state.person_link["call_name"] == "anh Khánh"

    # LocalTalk.only_talk keeps face checks/greetings in KB002 even during post-gesture acting window
    lt = local_talk.LocalTalk()
    lt._core = w.d
    assert lt.only_talk("Bạn biết mình là ai không?") is True
    assert lt.only_talk("Bạn biết mình không?") is True
    assert lt.only_talk("Xin chào robot.") is True


def test_who_is_in_front_is_asked_in_many_ways():
    from hb_voice.kb002 import person_identity

    def asks(q):
        return person_identity.classify_identity_intent(q)[0] == "check_recognition"
    for q in ("Bạn có nhận ra ai không?", "Có nhận ra ai đây không?", "R1 ơi, biết ai đây không?", "Nhìn xem ai đây?", "Ai đây?", "Ai đây nào", "Mình là ai?", "Đố em biết anh là ai",
              "Bạn biết ai đang đứng đây không?", "Có nhận ra ai đứng trước mặt không?", "Em có nhận ra anh không?"):
        assert asks(q), q
    for q in ("Bạn là ai?", "Em là ai?", "Em là ai vậy?", "Con là ai?", "Người trong ảnh là ai?", "Có nhận ra ai trong phòng không?", "Bạn có biết ai là Bác Hồ không?", "Ai đây là người Nghệ An?", "Có ai không?",
              "Bạn biết ai hát hay không?", "Mình là An"):
        assert not asks(q), q


def test_repeat_check_recognition_and_negative_question_and_memory_link(tmp_path):
    from hb_voice.kb002 import person_identity

    # Negative/rhetorical phrasing must trigger check_recognition
    for q in ("Bạn không biết mình là ai à?", "Không nhận ra mình à?", "Quên mặt mình rồi à?", "Chưa nhận ra tôi à?"):
        intent, _ = person_identity.classify_identity_intent(q)
        assert intent == "check_recognition", q

    store = PersonStore(tmp_path / "people.json", match_threshold=0.65, margin_threshold=0.10)
    store.import_admin(
        admin_id="k1",
        display_name="Khánh",
        call_name="anh Khánh",
        samples=[FaceSample(faces=1, quality=0.9, vector=VEC_MINH)],
    )

    # Status/recognition questions must NOT be treated as confirmation refusal!
    assert person_identity.is_confirm_no("Đây, thấy mình live chưa?") is False
    assert person_identity.is_confirm_no("Thấy mình chưa") is False
    assert person_identity.is_confirm_no("Không, thôi đi") is True

    # First check fails (timeout) -> must NOT arm await_name; repeating lookup succeeds & syncs honorific!
    attempt = {"n": 0}
    async def cap(purpose):
        attempt["n"] += 1
        if attempt["n"] == 1:
            return FaceSample(faces=0, quality=0.0, error="timeout")
        return FaceSample(faces=1, quality=0.92, vector=VEC_MINH_SESSION2)

    w = _world(store, cap)
    r1 = w.ask("Bạn biết mình là ai không?")
    assert r1.why == "identity_check"
    assert w.d.v3_state.pending_enrollment is None
    r2 = w.ask("Bạn biết mình là ai không?")
    assert r2.why == "identity_check"
    assert "anh Khánh" in r2.said[0]
    assert w.d.v3_state.user_honorific == "anh"

    # After face recognition sets person_link, memory_get ("tên mình là gì?") knows "anh Khánh"
    r3 = w.ask("Bạn không biết mình là ai à?")
    assert r3.why == "identity_check"
    assert "anh Khánh" in r3.said[0]
    r4 = w.ask("Mình tên là gì nhỉ?")
    assert "Khánh" in r4.said[0]


def test_recognition_llm_context_honorific_persistence_and_cleanup(tmp_path):
    from hb_voice.kb002 import v3

    store = PersonStore(tmp_path / "people.json", match_threshold=0.65, margin_threshold=0.10)
    store.import_admin(
        admin_id="k1",
        display_name="Khánh",
        call_name="anh Khánh",
        samples=[FaceSample(faces=1, quality=0.9, vector=VEC_MINH)],
    )
    prompts_seen = []

    def natural_llm(messages, **kwargs):
        sys_txt = messages[0]["content"]
        prompts_seen.append(sys_txt)
        if "phân loại" in sys_txt.lower() or "domain" in sys_txt.lower():
            return "social"
        if "ĐÃ NHẬN RA" in sys_txt:
            return "Em nhận ra ngay mà, anh Khánh chứ ai nữa!"
        if "CHƯA THẤY RÕ" in sys_txt:
            return "Em chưa thấy rõ mặt anh trong camera, anh đứng vào giữa chút rồi hỏi lại em nhé."
        return "Dạ em nhớ rồi, anh Khánh cần em giúp gì nữa ạ?"

    samples = [
        FaceSample(faces=0, quality=0.0, vector=None),
        FaceSample(faces=1, quality=0.92, vector=VEC_MINH_SESSION2),
    ]
    w = _world(store, lambda p: samples.pop(0), llm=natural_llm)

    # 1) Nobody in frame -> LLM answers naturally without arming await_name or leaking vectors
    r0 = w.ask("Biết mình là ai không?")
    assert r0.why == "identity_check"
    assert w.d.v3_state.pending_enrollment is None
    assert any("giữa" in s for s in r0.said)

    # 2) Recognized -> a prepared friendly line without the model, syncs user_honorific='anh'
    r1 = w.ask("Biết mình là ai không?")
    assert r1.why == "identity_check"
    assert any("anh Khánh" in s and "nhận ra" not in s for s in r1.said) and not any("ĐÃ NHẬN RA" in p for p in prompts_seen)
    assert w.d.v3_state.user_honorific == "anh"
    assert all("0.88" not in p and "0.9" not in p for p in prompts_seen)

    # 3) Casual "mình ..." follow-up does NOT wipe elder honorific while person_link is active
    v3.update_honorific(w.d.v3_state, "Mình muốn hỏi một chút")
    assert w.d.v3_state.user_honorific == "anh"

    # 4) Self-intro while linked to anh Khánh addresses him as 'anh' and robot as 'em'
    r_intro = w.ask("Robot giới thiệu bản thân đi")
    assert r_intro.why == "identity"
    assert any("em" in s.lower() and "bạn" not in s.lower() for s in r_intro.said), r_intro.said

    # 5) Subsequent chat turn receives 'anh Khánh' + 'em' addressing in system prompt
    prompts_seen.clear()
    w.ask("Đúng rồi đó")
    assert any("anh Khánh" in p and "robot xưng 'em'" in p for p in prompts_seen)

    # 6) Denying identity clears BOTH person_link and user_honorific
    w.ask("Mình không phải Khánh")
    assert w.d.v3_state.person_link is None
    assert w.d.v3_state.user_honorific is None


def test_expanded_elder_self_honorific_detection():
    from hb_voice.kb002 import v3

    positives = [
        ("Em tìm giúp anh cái ghế", "anh"),
        ("Chị cần tìm cái cặp", "chị"),
        ("Em ơi đi tới bình cứu hỏa giúp anh", "anh"),
        ("Anh bảo tìm cái bàn", "anh"),
    ]
    for text, expected in positives:
        assert v3.detect_honorific(text) == expected, f"{text!r} -> {v3.detect_honorific(text)!r}"
        st = v3.DialogueState()
        v3.update_honorific(st, text)
        assert st.user_honorific == expected, f"{text!r} -> {st.user_honorific!r}"

    negatives = [
        "Tìm giúp anh ấy cái ghế",
        "Chị gái tôi ở đây",
        "Hỏi anh trai kia đi",
    ]
    for text in negatives:
        assert v3.detect_honorific(text) is None, f"false positive for {text!r}: {v3.detect_honorific(text)!r}"
