"""Tests for Step 2: continuous parallel FaceModel || YOLO26n session body appearance matching and 1.8s LLM cap."""
import asyncio
import io
import time
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageDraw, ImageEnhance

from hb_voice import faces
from hb_voice.kb002 import body_model, face_model
from hb_voice.kb002.person_identity import FaceSample, PersonStore
from test_evidence_dispatch import World

VEC_KHANH = [0.9, 0.1, 0.0, 0.0]
VEC_STRANGER = [0.0, 0.0, 0.95, 0.05]


def _make_person_image(shirt_rgb, pants_rgb, *, brightness=1.0):
    im = Image.new("RGB", (640, 480), (190, 190, 190))
    dr = ImageDraw.Draw(im)
    # Person box (220, 60, 420, 460)
    dr.ellipse((280, 65, 360, 145), fill=(215, 175, 145))
    dr.rectangle((220, 145, 420, 320), fill=shirt_rgb)
    dr.rectangle((230, 320, 410, 460), fill=pants_rgb)
    if brightness != 1.0:
        im = ImageEnhance.Brightness(im).enhance(brightness)
    return im, (220.0, 60.0, 420.0, 460.0)


def test_body_descriptor_and_find_for_face():
    im1, box1 = _make_person_image((25, 60, 140), (35, 40, 50))
    im1_dim, _ = _make_person_image((25, 60, 140), (35, 40, 50), brightness=0.80)
    im2, box2 = _make_person_image((195, 40, 40), (30, 30, 35))

    d1 = body_model.body_descriptor(im1, box1)
    d1_dim = body_model.body_descriptor(im1_dim, box1)
    d2 = body_model.body_descriptor(im2, box2)
    assert d1 is not None and d1_dim is not None and d2 is not None
    assert body_model._cosine(d1, d1_dim) > 0.85
    assert body_model._cosine(d1, d2) < 0.35

    # Two people in frame -> find_for_face selects the exact person box containing face_box
    pb_left = body_model.PersonBox(0.9, (40.0, 60.0, 240.0, 460.0), d1)
    pb_right = body_model.PersonBox(0.9, (380.0, 60.0, 580.0, 460.0), d2)
    seen = body_model.BodySeen(2, pb_left.box, pb_left.vector, (pb_left, pb_right), "several")
    picked = body_model.find_for_face(seen, (440.0, 75.0, 520.0, 150.0))
    assert picked == d2


def test_session_body_memory_match_ttl_margin_and_clear():
    now = [100.0]
    mem = body_model.SessionBodyMemory(clock=lambda: now[0])
    v_blue = [1.0, 0.0, 0.0, 0.0]
    v_blue_shift = [0.95, 0.31, 0.0, 0.0]
    v_red = [0.0, 0.0, 1.0, 0.0]

    assert mem.remember("p1", "anh Khánh", 1, v_blue) is True
    # Single turned-away person matches
    m = mem.match_sample(FaceSample(faces=0, quality=0.0, vector=None, body_persons=1, body_vector=v_blue_shift))
    assert m is not None and m.status == "matched" and m.call_name == "anh Khánh" and m.source == "body"
    # Different shirt does not match
    assert mem.match_sample(FaceSample(faces=0, quality=0.0, vector=None, body_persons=1, body_vector=v_red)) is None
    # 0 people or 2+ people never match
    assert mem.match_sample(FaceSample(faces=0, quality=0.0, vector=None, body_persons=0, body_vector=v_blue)) is None
    assert mem.match_sample(FaceSample(faces=0, quality=0.0, vector=None, body_persons=2, body_vector=v_blue)) is None
    # TTL expiry clears stale outfit
    now[0] += body_model.TTL_S + 10.0
    assert mem.match_sample(FaceSample(faces=0, quality=0.0, vector=None, body_persons=1, body_vector=v_blue)) is None
    # Re-add and verify clear()
    mem.remember("p1", "anh Khánh", 1, v_blue)
    mem.clear()
    assert mem.match_sample(FaceSample(faces=0, quality=0.0, vector=None, body_persons=1, body_vector=v_blue)) is None


def test_parallel_face_body_turned_away_stranger_override_and_llm_cap(tmp_path):
    store = PersonStore(tmp_path / "people.json", match_threshold=0.65, margin_threshold=0.10)
    store.import_admin(
        admin_id="k1",
        display_name="Khánh",
        call_name="anh Khánh",
        samples=[FaceSample(faces=1, quality=0.9, vector=VEC_KHANH)],
    )
    v_outfit = [1.0, 0.0, 0.0, 0.0]
    v_outfit_turned = [0.96, 0.28, 0.0, 0.0]
    samples = [
        # 1) Front face + body -> face matches & anchors outfit
        FaceSample(faces=1, quality=0.9, vector=VEC_KHANH, body_persons=1, body_vector=v_outfit, body_for_face=v_outfit),
        # 2) Turned away (0 faces) + same outfit -> body fallback keeps anh Khánh!
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=1, body_vector=v_outfit_turned),
        # 3) Clear front-facing stranger wearing SAME outfit -> face MUST win and REJECT!
        FaceSample(faces=1, quality=0.9, vector=VEC_STRANGER, body_persons=1, body_vector=v_outfit, body_for_face=v_outfit),
        #    and the second picture, where they have turned away, does not make anh Khánh of them
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=1, body_vector=v_outfit),
        # 4) 2 people turned away -> never guess
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=2, body_vector=v_outfit),
        # 5) After deny_identity -> body_memory cleared, turned-away no longer matches
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=1, body_vector=v_outfit),
    ]

    def fast_llm(messages, **kwargs):
        sys_txt = messages[0]["content"]
        if "ĐÃ NHẬN RA" in sys_txt:
            return "Dạ em nhận ra ngay mà, anh Khánh đó!"
        if "NHIỀU NGƯỜI" in sys_txt:
            return "Đông người quá, từng người đứng gần giúp em nhé!"
        return "Em chưa nhận ra, bạn giới thiệu tên nha!"

    w = World(
        sees=[],
        v3_llm=fast_llm,
        prefer=lambda g: "local",
        person_store=store,
        face_capture=lambda p: samples.pop(0),
        face_lookup_timeout_s=0.5,
    )
    w.d.body_memory = body_model.SessionBodyMemory()

    # 1) Face matches anh Khánh and anchors outfit
    r1 = w.ask("Biết mình là ai không?")
    assert any("anh Khánh" in s for s in r1.said)
    # 2) Turned away (0 faces) -> still recognized as anh Khánh via body appearance!
    r2 = w.ask("Biết mình là ai không?")
    assert any("anh Khánh" in s for s in r2.said)
    assert w.d.v3_state.user_honorific == "anh"
    # 3) Clear front-facing stranger in same shirt -> MUST NOT match anh Khánh!
    r3 = w.ask("Biết mình là ai không?")
    assert all("anh Khánh" not in s for s in r3.said)
    # 4) Two people turned away -> MUST NOT guess anh Khánh!
    r4 = w.ask("Biết mình là ai không?")
    assert all("anh Khánh" not in s for s in r4.said)
    # 5) Deny clears body memory
    w.ask("Mình không phải Khánh")
    r5 = w.ask("Biết mình là ai không?")
    assert all("anh Khánh" not in s for s in r5.said)

    # 6) Slow LLM on check_recognition is capped (~1.8s) instead of stalling 6s
    def slow_llm(messages, **kwargs):
        time.sleep(3.5)
        return "Quá chậm rồi"

    w_slow = World(
        sees=[],
        v3_llm=slow_llm,
        prefer=lambda g: "local",
        person_store=store,
        face_capture=lambda p: FaceSample(faces=1, quality=0.9, vector=VEC_KHANH),
        face_lookup_timeout_s=0.5,
        turn_budget_s=6.0,
    )
    async def timed_ask():
        t0 = time.monotonic()
        r = await w_slow.d.answer("Biết mình là ai không?")
        return r, time.monotonic() - t0

    r_slow, elapsed = asyncio.run(timed_ask())
    assert elapsed < 2.2, f"Expected ~1.8s cap, took {elapsed:.2f}s"
    assert r_slow.trace.get("llm_timeouts", 0) >= 1
    assert any("anh Khánh" in s for s in r_slow.said)


def test_faces_memory_sample_parallel_runs_both_and_matches_turned_away(tmp_path):
    store = PersonStore(tmp_path / "people.json", match_threshold=0.65, margin_threshold=0.10)
    store.import_admin(
        admin_id="k1",
        display_name="Khánh",
        call_name="anh Khánh",
        samples=[FaceSample(faces=1, quality=0.9, vector=VEC_KHANH, encoder_version=face_model.VERSION)],
    )
    im, box = _make_person_image((30, 70, 150), (40, 40, 50))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    jpg = buf.getvalue()
    vec = body_model.body_descriptor(im, box)

    state = {"turned": False}
    def fake_face(rgb, limits):
        if state["turned"]:
            return face_model.Seen(0, 0.0, None, "nobody", None)
        return face_model.Seen(1, 0.92, VEC_KHANH, "ok", (280.0, 65.0, 360.0, 145.0))

    def fake_body(rgb):
        return body_model.BodySeen(1, box, vec, (body_model.PersonBox(0.95, box, vec),), "ok")

    mem = faces.Memory(store, load=lambda: fake_face, body_load=lambda: fake_body)
    s1 = asyncio.run(mem.sample(jpg, "lookup"))
    m1 = mem.match_sample(s1)
    assert m1.status == "matched" and m1.call_name == "anh Khánh"

    state["turned"] = True
    s2 = asyncio.run(mem.sample(jpg, "lookup"))
    assert s2.faces == 0 and s2.body_persons == 1 and s2.body_vector is not None
    m2 = mem.match_sample(s2)
    assert m2.status == "matched" and m2.call_name == "anh Khánh" and m2.source == "body"


def test_absence_stranger_and_idle_timeout_reset_em_back_to_minh(tmp_path):
    store = PersonStore(tmp_path / "people.json", match_threshold=0.65, margin_threshold=0.10)
    store.import_admin(
        admin_id="k1",
        display_name="Khánh",
        call_name="anh Khánh",
        samples=[FaceSample(faces=1, quality=0.9, vector=VEC_KHANH)],
    )
    now = [1000.0]
    samples = [
        FaceSample(faces=1, quality=0.9, vector=VEC_KHANH, body_persons=1),
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=0),
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=0),
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=0),
        FaceSample(faces=1, quality=0.9, vector=VEC_KHANH, body_persons=1),
        FaceSample(faces=1, quality=0.9, vector=VEC_STRANGER, body_persons=1),
        FaceSample(faces=1, quality=0.9, vector=VEC_STRANGER, body_persons=1),
        FaceSample(faces=1, quality=0.9, vector=VEC_KHANH, body_persons=1),
    ]
    w = World(
        sees=[],
        v3_llm=lambda *a, **kw: "social",
        prefer=lambda g: "local",
        person_store=store,
        face_capture=lambda p: samples.pop(0),
        face_lookup_timeout_s=0.5,
    )
    w.ledger.clock = lambda: now[0]

    # 1) Recognized -> em / anh Khánh
    w.ask("Chào R1")
    assert w.d.v3_state.person_link is not None and w.d.v3_state.user_honorific == "anh"

    # 2) Brief 3s absence (< 15s grace) -> keeps anh Khánh
    now[0] += 3.0
    w.ask("Biết mình là ai không?")
    assert w.d.v3_state.person_link is not None and w.d.v3_state.user_honorific == "anh"

    # 3) Absent >= 15s and camera sees 0 people -> resets to neutral 'mình / bạn'!
    now[0] += 20.0
    w.ask("Biết mình là ai không?")
    assert w.d.v3_state.person_link is None and w.d.v3_state.user_honorific is None
    assert w.d.v3_state.robot_self() == "mình"

    # 4) Re-recognized, then a clear front-facing stranger in two pictures of one turn resets at once
    now[0] += 2.0
    w.ask("Chào R1")
    assert w.d.v3_state.user_honorific == "anh"
    now[0] += 2.0
    w.ask("Chào R1")
    assert w.d.v3_state.person_link is None and w.d.v3_state.user_honorific is None

    # 5) Re-recognized, then 95s of pure silence/idle resets even on non-camera turn!
    now[0] += 2.0
    w.ask("Chào R1")
    assert w.d.v3_state.user_honorific == "anh"
    now[0] += 95.0
    r_idle = w.ask("Robot giới thiệu bản thân đi")
    assert w.d.v3_state.person_link is None and w.d.v3_state.user_honorific is None
    assert any("mình" in s.lower() for s in r_idle.said)


def test_one_bad_picture_does_not_forget_the_person(tmp_path):
    """A blurred or badly lit frame looks like a stranger. The next picture decides; until then the name is not used."""
    store = PersonStore(tmp_path / "people.json", match_threshold=0.65, margin_threshold=0.10)
    store.import_admin(admin_id="k1", display_name="Khánh", call_name="anh Khánh", samples=[FaceSample(faces=1, quality=0.9, vector=VEC_KHANH)])
    khanh = FaceSample(faces=1, quality=0.9, vector=VEC_KHANH, body_persons=1)
    stranger = FaceSample(faces=1, quality=0.9, vector=VEC_STRANGER, body_persons=1)
    turned = FaceSample(faces=1, quality=0.2, vector=None, body_persons=1)
    samples = [khanh, stranger, khanh, stranger, turned]
    w = World(sees=[], v3_llm=lambda *a, **kw: "social", prefer=lambda g: "local", person_store=store,
              face_capture=lambda p: samples.pop(0), face_lookup_timeout_s=0.5)
    w.ask("Chào R1")
    assert w.d.linked_name == "anh Khánh"
    w.ask("Biết mình là ai không?")     # the stranger was a bad picture
    assert w.d.linked_name == "anh Khánh" and w.d.v3_state.user_honorific == "anh" and len(samples) == 2
    w.ask("Biết mình là ai không?")     # the second picture says nothing
    assert w.d.linked_name is None and w.d.v3_state.user_honorific == "anh" and samples == []
    # A look for something else (inspect_camera) brings one picture: with the one before it is certain.
    w.d.note_person_not_seen(stranger, w.d._match_person(stranger))
    assert w.d.v3_state.person_link is None and w.d.v3_state.user_honorific is None


def test_spoken_honorific_survives_camera_absence_and_idle_person_unlink(tmp_path):
    store = PersonStore(tmp_path / "people.json", match_threshold=0.65, margin_threshold=0.10)
    store.import_admin(
        admin_id="k1",
        display_name="Khánh",
        call_name="anh Khánh",
        samples=[FaceSample(faces=1, quality=0.9, vector=VEC_KHANH)],
    )
    now = [2000.0]
    samples = [
        FaceSample(faces=1, quality=0.9, vector=VEC_KHANH, body_persons=1),
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=0),
        FaceSample(faces=0, quality=0.0, vector=None, body_persons=0),
    ]
    w = World(
        sees=[],
        v3_llm=lambda *a, **kw: "social",
        prefer=lambda g: "local",
        person_store=store,
        face_capture=lambda p: samples.pop(0),
        face_lookup_timeout_s=0.5,
    )
    w.ledger.clock = lambda: now[0]

    # 1) Recognized by face -> person_link + user_honorific='anh'
    w.ask("Chào R1")
    assert w.d.v3_state.person_link is not None and w.d.v3_state.user_honorific == "anh"

    # 2) Speaker explicitly uses spoken "anh" -> now honorific belongs to speech!
    now[0] += 2.0
    w.ask("Anh muốn hỏi bạn tên gì?")
    assert w.d.v3_state.user_honorific == "anh"
    assert w.d.v3_state.person_link["set_honorific"] is False

    # 3) Speaker leaves frame >= 15s -> person_link clears, YET spoken "em / anh" stays intact!
    now[0] += 25.0
    w.ask("Biết mình là ai không?")
    assert w.d.v3_state.person_link is None
    assert w.d.v3_state.user_honorific == "anh"
    assert w.d.v3_state.robot_self() == "em"
