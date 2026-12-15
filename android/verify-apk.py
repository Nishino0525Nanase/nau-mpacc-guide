"""Check the built APK against dist; apksigner/aapt checks run separately in CI."""
from pathlib import Path
from zipfile import ZipFile
from collections import Counter
from datetime import date
import hashlib
import json
import math
import re
import sys
from urllib.parse import urlsplit


def verify_student_reviews(data):
    """Reject partial or unlinked review dossiers before distributing offline data."""
    mentors = data.get("mentors", [])
    assert len(mentors) == 34, "Offline guide must retain all 34 mentors"
    assert len({m["id"] for m in mentors}) == 34, "Duplicate mentor ids"
    registry = data["sourceRegistry"]
    statuses = {"mpacc_guidance", "non_mpacc_guidance", "guidance_unspecified",
                "course_only", "weak_mentions", "not_found"}
    all_review_ids = set()
    for mentor in mentors:
        dossier = mentor.get("studentReviews")
        assert isinstance(dossier, dict), "Missing mentor student-review dossier"
        assert dossier.get("coverageStatus") in statuses, "Invalid review coverage status"
        assert isinstance(dossier.get("verificationQuestions"), list), "Missing verification questions"
        reviews = dossier.get("reviews")
        assert isinstance(reviews, list), "Missing review records"
        review_ids = set()
        for review in reviews:
            review_id = review.get("id")
            assert review_id and review_id not in all_review_ids, "Missing or duplicate review id"
            all_review_ids.add(review_id)
            review_ids.add(review_id)
            assert review.get("attribution", {}).get("status") == "confirmed", "Unconfirmed attribution in named dossier"
            sources = review.get("sourceIds")
            assert sources and all(code in registry for code in sources), "Review has unknown or missing source"
            assert review.get("sourceUrl", "").startswith("https://"), "Review lacks HTTPS source link"
            assert review.get("firsthand") in (True, False, None), "Invalid firsthand status"
        for field in ("recommendationPoints", "concerns"):
            points = dossier.get(field)
            assert isinstance(points, list), "Missing recommendation or concern list"
            for point in points:
                refs = point.get("reviewIds")
                assert refs and set(refs).issubset(review_ids), "Editorial point lacks supporting mentor review"
                sources = point.get("sourceIds")
                assert sources and all(code in registry for code in sources), "Editorial point lacks registered sources"
        if dossier["coverageStatus"] == "not_found":
            assert not reviews and not dossier["recommendationPoints"] and not dossier["concerns"], "Missing evidence cannot create a recommendation or caution"
    serialized = json.dumps(data, ensure_ascii=False)
    assert not re.search(r"(?:ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)", serialized), "Credential material in reading data"


def check_package_info(info, gradle):
    code = re.search(r"(?m)^\s*versionCode\s+(\d+)\s*$", gradle).group(1)
    version = re.search(r"(?m)^\s*versionName\s+'([\d.]+)'", gradle).group(1)
    expected = f"package: name='cn.nau.mpacc.guide' versionCode='{code}' versionName='{version}'"
    assert info.startswith(expected), "APK package or version differs from the Android build configuration"
    assert "application-debuggable" not in info, "Debuggable release package"


def check_release_signer(report):
    expected = "5ccc0ee83c6b431026e864fa1d15b962a0e4f5e948a43930eb5939aa473d5d29"
    certs = re.findall(r"Signer #\d+ certificate SHA-256 digest: ([a-fA-F0-9]+)", report)
    assert certs == [expected], "Release signing certificate differs from the installed edition"


def verify_apk(apk, project):
    with ZipFile(apk) as package:
        names = set(package.namelist())
        assert not any(name.lower().endswith((".apk", ".apk.sha256")) for name in names), "Nested installer or checksum in reading assets"
        for required in ("AndroidManifest.xml", "classes.dex", "resources.arsc"):
            assert required in names, f"Not an installable Android package: missing {required}"
        for source in sorted((project / "dist").rglob("*")):
            if not source.is_file() or source.name.endswith((".apk", ".apk.sha256")):
                continue
            relative = source.relative_to(project / "dist")
            if relative.parts[:2] == ('media', 'music'):
                continue
            target = "assets/guide/" + relative.as_posix()
            assert target in names, f"Missing offline asset: {target}"
            assert hashlib.sha256(package.read(target)).digest() == hashlib.sha256(source.read_bytes()).digest(), f"Stale offline asset: {target}"
        data = json.loads(package.read("assets/guide/data/site-data.json"))
        verify_student_reviews(data)
        verify_internships(data)
        verify_music_playlist(data)
        audio_suffixes = ('.mp3', '.m4a', '.aac', '.ogg', '.oga', '.wav', '.flac', '.opus')
        assert not any(name.lower().endswith(audio_suffixes) for name in names), "Audio recordings must not be distributed inside the guide APK"
        assert not any(name.startswith('assets/guide/media/music/') for name in names), "Website music resources must remain outside the APK"


def verify_internships(data):
    """Ensure the offline internship guide retains its evidence boundaries."""
    guide = data.get("internships")
    assert isinstance(guide, dict), "Missing offline internship resources"
    firms = guide.get("firms", [])
    counts = guide.get("counts")
    assert isinstance(counts, dict), "Missing internship resource counts"
    assert isinstance(firms, list) and firms, "Missing internship firms"
    firm_ids = [firm.get("id") for firm in firms]
    assert all(isinstance(firm_id, str) and firm_id for firm_id in firm_ids), "Missing internship firm id"
    assert len(set(firm_ids)) == len(firms), "Duplicate internship firm ids"
    assert counts.get("firmCount") == len(firms), "Internship firm count differs from current data"
    groups = Counter(firm.get("group") for firm in firms)
    assert set(groups).issubset({"big_four", "domestic", "enterprise"}), "Unknown internship firm group"
    assert groups["big_four"] == counts.get("bigFourCount") == 4, "Four international firms required"
    assert groups["domestic"] == counts.get("domesticFirmCount"), "Domestic firm count differs from current data"
    assert groups["enterprise"] == counts.get("enterpriseCount", 0), "Enterprise count differs from current data"
    statuses = {"program_open", "program_announced", "listing_seen", "entry_only", "closed", "historical", "upcoming"}
    kinds = {"internship_program", "job_listing", "channel", "historical", "graduate_recruitment", "preparation_program", "organization_reference"}
    registry = data["sourceRegistry"]
    ids = set()
    for firm in firms:
        assert firm.get("entryLinks"), "Firm lacks a recruitment entry"
        for entry in firm["entryLinks"]:
            assert entry.get("url", "").startswith(("https://", "http://")), "Invalid recruitment entry URL"
        assert firm.get("resources"), "Firm lacks resource records"
        for resource in firm["resources"]:
            assert resource.get("id") and resource["id"] not in ids, "Duplicate or missing internship resource id"
            ids.add(resource["id"])
            assert resource.get("status") in statuses and resource.get("kind") in kinds, "Unknown internship resource classification"
            sources = resource.get("sourceIds")
            assert sources and all(code in registry for code in sources), "Internship resource lacks registered sources"
            assert resource.get("url", "").startswith(("https://", "http://")), "Invalid internship source URL"
            assert isinstance(resource.get("cityTags"), list), "Missing explicit project-city list"
            assert all(field in resource for field in ("applicationWindow", "period", "deadline")), "Application window, implementation period and deadline must remain separate"
            deadline = resource["deadline"]
            assert deadline is None or isinstance(deadline, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:（[^（）\r\n]+）)?", deadline), "Unknown deadline must remain null; a known date may retain its scope note"
            if deadline is not None:
                try:
                    date.fromisoformat(deadline[:10])
                except ValueError as error:
                    raise AssertionError("Invalid internship deadline date") from error
            assert resource.get("summary"), "Missing internship resource context"
            if resource["status"] != "entry_only":
                assert resource.get("limits"), "Missing program or listing scope limits"
            if resource["kind"] in ("graduate_recruitment", "preparation_program", "organization_reference"):
                assert resource["status"] != "program_open", "Non-internship program mislabeled as an open internship window"
    assert counts.get("resourceCount") == len(ids), "Internship resource count differs from current data"


def verify_music_playlist(data):
    """Validate playlist records and site-relative streams; recordings stay on the website."""
    playlist = data.get('musicPlaylist')
    assert isinstance(playlist, dict), 'Missing music playlist'
    assert set(playlist).issubset({'title', 'subtitle', 'ownerLabel', 'artist', 'intro', 'totalDurationSeconds', 'tracks'}), 'Unexpected playlist payload field'
    tracks = playlist.get('tracks', [])
    assert len(tracks) == 19 and len({track.get('id') for track in tracks}) == 19, 'Missing or duplicate playlist tracks'
    total = 0.0
    forbidden_fields = {'audio_url', 'src', 'base64', 'lyrics', 'filePath', 'path', 'libraryFileId', 'library_file_id'}
    for track in tracks:
        assert set(track).issubset({'id', 'title', 'artist', 'album', 'version', 'durationSeconds', 'fileNameAliases', 'listeningLinks', 'audioUrl', 'audioBytes', 'audioSha256'}), 'Unexpected track payload field'
        assert track.get('id') and track.get('title') and track.get('artist') == '华晨宇', 'Invalid playlist identity'
        assert track.get('album') and track.get('version') in ('专辑版', '现场版'), 'Missing album or recording version'
        duration = track.get('durationSeconds')
        assert isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration) and duration > 0, 'Invalid playlist duration'
        total += duration
        assert not forbidden_fields.intersection(track), 'Playlist must not contain audio payloads, lyrics or private paths'
        if 'audioUrl' in track:
            stream = track['audioUrl']
            assert isinstance(stream, str) and re.fullmatch(r'\./media/music/' + re.escape(track['id']) + r'\.(?:mp3|m4a)', stream), 'Audio URL must name this track in the website music directory'
        if 'audioBytes' in track:
            size = track['audioBytes']
            assert 'audioUrl' in track and isinstance(size, int) and not isinstance(size, bool) and size > 0, 'Invalid website audio size'
        if 'audioSha256' in track:
            digest = track['audioSha256']
            assert 'audioUrl' in track and isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest), 'Invalid website audio checksum'
        aliases = track.get('fileNameAliases')
        assert aliases and all(isinstance(alias, str) and alias and '/' not in alias and '\\' not in alias and ':' not in alias for alias in aliases), 'Local-file matching aliases must be basenames only'
        links = track.get('listeningLinks')
        assert links, 'Missing official listening/search entry'
        for link in links:
            assert set(link).issubset({'label', 'url', 'type', 'platform', 'versionNote'}), 'Unexpected listening-link payload field'
            uri = urlsplit(link.get('url', ''))
            assert uri.scheme == 'https' and uri.hostname in ('y.qq.com', 'music.163.com') and uri.port in (None, 443) and not uri.username and not uri.password, 'Unexpected listening platform URL'
            assert link.get('type') in ('search', 'direct') and link.get('label') and link.get('versionNote'), 'Unqualified listening link'
    assert math.isclose(playlist.get('totalDurationSeconds', 0), total, abs_tol=0.1), 'Playlist duration total differs'
    serialized = json.dumps(playlist, ensure_ascii=False)
    assert not re.search(r'(?i)(?:data:audio|blob:|file://|libfile_|/workspace/|/Users/|[A-Z]:\\\\)', serialized), 'Private path or media payload in playlist metadata'


if __name__ == "__main__":
    apk = Path(sys.argv[1]).resolve()
    project = Path(__file__).resolve().parent.parent
    if apk.parent == project / "android/artifacts" and not apk.name.endswith("-test.apk"):
        check_package_info((apk.parent / "package-info.txt").read_text(), (project / "android/app/build.gradle").read_text())
        check_release_signer((apk.parent / "signature.txt").read_text())
    verify_apk(apk, project)
    print("PASS: APK structure, reading assets, 34 mentor dossiers, current internship firms and 19 music records match (installers and website audio excluded)")
