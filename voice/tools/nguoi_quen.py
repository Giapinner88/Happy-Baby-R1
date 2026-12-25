#!/usr/bin/env python3
"""Người quen của robot: thêm từ ảnh, xem, xóa. Chạy trên robot, bằng Python của giọng nói. Xem docs/voice.md, mục "Nhớ mặt người quen".

    nguoi_quen.py them --ma khanh --ten "Khánh" --goi "anh Khánh" anh1.jpg anh2.jpg
    nguoi_quen.py xem
    nguoi_quen.py thu anh.jpg
    nguoi_quen.py xoa --ma khanh        (hoặc --id p-..., lấy từ lệnh xem)

Robot đang chạy tự đọc lại danh sách. Ảnh không được chép vào đâu cả, chỉ đặc trưng khuôn mặt được giữ.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hb_voice import faces  # noqa: E402

STORE = "/var/lib/hbnew_voice/" + faces.NAME
WHY = {"nobody": "không thấy mặt", "several": "có nhiều người", "small": "mặt quá nhỏ, đứng gần hơn", "turned": "mặt quay đi quá nhiều", "blurred": "ảnh mờ"}


def looks(model, paths, limits):
    """[(path, FaceSample or None, why)]"""
    from PIL import Image, ImageOps
    from hb_voice.kb002 import face_model
    from hb_voice.kb002.person_identity import FaceSample
    for path in paths:
        with Image.open(path) as image:
            seen = model(ImageOps.exif_transpose(image).convert("RGB"), limits)
        yield path, FaceSample(seen.faces, seen.quality, seen.vector, face_model.VERSION) if seen.vector else None, WHY.get(seen.why, "dùng được")


def main(argv=None, load=faces.load_model):
    parser = argparse.ArgumentParser(description="Người quen của robot")
    parser.add_argument("--kho", default=STORE, help="tệp danh sách (mặc định %(default)s)")
    what = parser.add_subparsers(dest="viec", required=True)
    add = what.add_parser("them", help="thêm một người từ ảnh")
    add.add_argument("--ma", required=True, help="mã riêng, mỗi người một mã")
    add.add_argument("--ten", required=True)
    add.add_argument("--goi", help="cách robot gọi, ví dụ: anh Khánh")
    add.add_argument("anh", nargs="+")
    what.add_parser("xem", help="danh sách người quen")
    test = what.add_parser("thu", help="ảnh này là ai")
    test.add_argument("anh", nargs="+")
    drop = what.add_parser("xoa", help="xóa hẳn một người")
    one = drop.add_mutually_exclusive_group(required=True)
    one.add_argument("--ma")
    one.add_argument("--id")
    given = parser.parse_args(argv)
    if not Path(given.kho).parent.is_dir():
        print("Không có thư mục", Path(given.kho).parent)
        return 1
    store = faces.open_store(given.kho)
    if given.viec == "xem":
        for p in store.active_profiles():
            print(p.person_id, p.admin_id or "(tự đăng ký)", p.display_name, "gọi là:", p.call_name, "số mẫu:", len(p.templates))
        print("Tổng:", len(store.active_profiles()))
        return 0
    if given.viec == "xoa":
        person = given.id or store.admin_to_person.get(given.ma)
        if person is None or store.get(person) is None:
            print("Không có người này")
            return 1
        store.delete_profile(person, verified=True)
        print("Đã xóa")
        return 0
    from hb_voice.kb002 import face_model
    seen = list(looks(load(), given.anh, face_model.KNOW if given.viec == "thu" else face_model.ADD))
    if given.viec == "thu":
        for path, sample, why in seen:
            match = store.match_sample(sample) if sample else None
            print(path, "->", why if match is None else f"{match.call_name} ({match.score:.2f})" if match.status == "matched"
                  else f"không nhận ra ({match.status}, {match.score:.2f})")
        return 0
    for path, _, why in seen:
        print(path, "->", why)
    samples = [sample for _, sample, _ in seen if sample]
    if not samples:
        print("Không ảnh nào dùng được, chưa lưu gì")
        return 1
    done = store.import_admin(admin_id=given.ma, display_name=given.ten, call_name=given.goi, samples=samples)
    print({"created": f"Đã lưu {given.ten} với {len(samples)} mẫu", "unchanged": "Mã này đã có. Muốn thay ảnh thì xóa rồi thêm lại",
           "conflict_review": "Mặt này rất giống một người đã có tên khác, chưa lưu"}.get(done["status"], f"Chưa lưu: {done.get('reason')}"))
    return 0 if done["status"] in ("created", "unchanged") else 1


if __name__ == "__main__":
    sys.exit(main())
