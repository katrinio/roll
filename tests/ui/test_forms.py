"""The forms that the other files do not send: each is filled in completely and saved."""

from functools import partial
from unittest.mock import Mock

import pytest
from playwright.sync_api import expect

from roll.app.workspace import equipment, rolls, stock
from tests.ui import test_browser


def fill(form, **fields):
    for name, value in fields.items():
        field = form.locator(f"[name={name}]")
        if isinstance(value, bool):
            field.set_checked(value)
        elif name in ("mount_choice", "film_format"):
            field.select_option(value)
        else:
            field.fill(value)


def delete(page, scope):
    page.once("dialog", lambda dialog: dialog.accept())
    scope.get_by_role("button", name="Delete").click()


@pytest.fixture
def add(site):
    """Adds a camera, a lens or an adapter in Equipment."""
    site.page.goto(site.url + "#equipment", wait_until="networkidle")

    def add(kind, **fields):
        site.page.get_by_role("button", name=f"Add {kind}").first.click()
        form = site.page.locator(f"#{kind}-add")
        fill(form, **fields)
        form.locator(".primary").click()
        expect(form).to_be_hidden()

    return add


def edit(card, kind):
    card.locator("summary").click()
    card.get_by_role("button", name=f"Edit {kind}").click()
    return card.locator("form")


def save(form):
    form.get_by_role("button", name="Save").click()
    expect(form).to_be_hidden()


def test_cameras(site, add):
    def saved():
        cameras = equipment.cameras(site.conn)
        return {c["name"]: (c["interchangeable"], c["mount"]) for c in cameras}

    add("camera", name="Trip 35")
    add("camera", name="F3", interchangeable=True, mount_choice="other", mount="Nikon F")  # fmt: skip
    add("camera", name="FM2", interchangeable=True, mount_choice="mount:Nikon F")
    add("camera", name="KM", interchangeable=True)
    add("camera", name="K1000", interchangeable=True, mount_choice="camera:KM")
    assert saved() == {
        "Trip 35": (False, None),
        "F3": (True, "Nikon F"),
        "FM2": (True, "Nikon F"),
        "KM": (True, "KM mount"),
        "K1000": (True, "KM mount"),
    }

    cards = site.page.locator("#camera-list > li")
    card = cards.filter(has=site.page.locator("h2[title='Trip 35']"))
    for fields, expected in (
        (dict(interchangeable=True, mount_choice="mount:Nikon F"), (True, "Nikon F")),
        (dict(interchangeable=False), (False, None)),
    ):
        form = edit(card, "camera")
        fill(form, **fields)
        save(form)
        assert saved()["Trip 35"] == expected
    edit(card, "camera")
    delete(site.page, card)
    expect(cards).to_have_count(4)


def test_lenses(site, add):
    def saved():
        (lens,) = equipment.lenses(site.conn)
        names = "name", "focal", "aperture", "mount", "macro", "comment"
        return tuple(lens[name] for name in names)

    add("camera", name="FM2", interchangeable=True)
    add("lens", name="Nikkor", focal="50", aperture="1.4", macro=True, mount_choice="camera:FM2", comment="Old")  # fmt: skip
    assert saved() == ("Nikkor", "50mm", "f/1.4", "FM2 mount", True, "Old")

    site.page.locator("#lens-list a", has_text="Nikkor").click()
    about = site.page.locator("#lens-about")
    form = edit(about, "lens")
    fill(form, name="Nikkor AI", focal="35-70", aperture="3.5-4.5", macro=False, mount_choice="other", mount="Nikon F", comment="New")  # fmt: skip
    save(form)
    assert saved() == ("Nikkor AI", "35-70mm", "f/3.5-4.5", "Nikon F", False, "New")
    form = edit(about, "lens")
    fill(form, mount_choice="mount:FM2 mount")
    save(form)
    assert saved()[3] == "FM2 mount"
    edit(about, "lens")
    delete(site.page, about)
    expect(site.page.locator("#lens-list")).to_contain_text("No lenses yet")


def test_adapters(site, add):
    add("adapter", lens_mount="M42", camera_mount="Nikon F", name="Ring")
    (adapter,) = equipment.adapters(site.conn)
    found = adapter["name"], adapter["lens_mount"], adapter["camera_mount"]
    assert found == ("Ring", "M42", "Nikon F")
    card = site.page.locator("#adapter-list > li")
    card.locator("summary").click()
    delete(site.page, card)
    expect(card).to_contain_text("No adapters yet")


def test_every_field_of_a_roll(site):
    equipment.ensure_lens(site.conn, "Nikkor", "50", "1.4", "")
    roll = site.roll(keywords=["city"], features=["expired"])
    site.show(roll)
    site.page.get_by_role("button", name="Edit roll").click()
    form = site.page.locator("#detail .edit")
    # A camera typed into a roll has no lens type: the form asks once.
    form.get_by_role("button", name="Interchangeable").click()
    form.get_by_label("Nikkor").check()
    assert equipment.cameras(site.conn)[0]["interchangeable"]
    plain = dict(
        name="Nara",
        loaded_at="2025-07-03",
        comment="Rain",
        original_source="Binder 2",
        original_status="cut",
        digital_copy="NAS",
    )
    fill(form, **plain, film="Portra", film_iso="400", film_format="120", keywords="city, night", features="", exposure_index="200")  # fmt: skip
    form.get_by_role("button", name="Save roll").click()
    expect(site.page.locator("#detail h1")).to_have_text("Nara")
    saved = rolls.get(site.conn, roll)
    assert {name: getattr(saved, name) for name in plain} == plain
    assert (saved.film, saved.exposure_index) == ("Portra · ISO 400 · 120", 200)
    assert (saved.keywords, saved.features) == (["CITY", "NIGHT"], [])
    assert saved.lenses == ["Nikkor · 50mm · f/1.4"]


def test_tags_and_deleting_a_roll(site):
    roll = site.roll()
    site.show(roll)
    tags = site.page.locator("#detail .tags button")
    site.page.get_by_label("New tag").fill("city")
    site.page.get_by_role("button", name="Add tag").click()
    expect(tags).to_have_text(["CITY ×"])
    tags.click()
    expect(tags).to_have_count(0)
    assert rolls.get(site.conn, roll).keywords == []
    site.page.get_by_role("button", name="Edit roll").click()
    delete(site.page, site.page.locator("#detail .edit"))
    expect(site.page.locator("#fridge")).to_be_visible()
    assert rolls.list_all(site.conn) == []


def test_a_film_with_a_note_and_one_more(site):
    site.fridge()
    site.page.locator("#add-film").click()
    form = site.page.locator("#stock-add")
    fill(form, film="Gold", film_iso="200", film_format="35mm", quantity="2", comment="Old")  # fmt: skip
    form.locator(".primary").click()
    card = site.page.locator("#positions .card")
    card.get_by_role("button", name="Add one").click()
    expect(card.locator(".count")).to_have_text("×3")
    (item,) = stock.items(site.conn)
    assert (item.quantity, item.comment) == (3, "Old")


def test_the_answer_about_analytics_and_the_reports_after_it(open_case, monkeypatch):
    posthog = Mock()  # nothing leaves this computer
    monkeypatch.setattr("roll.web.analytics.Posthog", posthog)
    settings = partial(test_browser.server_settings, owner_id=2, posthog_key="phc_test")
    monkeypatch.setattr(test_browser, "server_settings", settings)
    with open_case(test_browser.ServerUploadCase()) as site:
        site.roll(status="archived", keywords=["city"])
        page = site.page
        page.goto(site.url)
        page.get_by_role("button", name="Allow").click()
        usage = page.locator("#usage button")
        expect(usage).to_have_text("on")
        for event, act in (
            ("archive_searched", lambda: page.select_option("[name=keywords]", "CITY")),
            ("archive_searched", lambda: page.select_option("#group", "film")),
            ("settings_menu_opened", page.locator("#settings-menu summary").click),
            ("section_opened", lambda: page.click("nav a[href='#fridge']")),
        ):
            with page.expect_response("**/api/usage"):
                act()
            assert posthog.return_value.capture.call_args.args == (event,)
        usage.click()
        page.get_by_role("button", name="No thanks").click()
        expect(usage).to_have_text("off")
