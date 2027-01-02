"""The header of every page and its menus, in rl web and rl serve."""

from playwright.sync_api import expect

from roll.app.workspace import stock
from tests.ui import test_browser

WIDTHS = (320, 360, 375, 390, 412, 520, 521, 720, 721, 768, 1440)

# What is outside the screen, covered by something else or too low to tap.
FAULTS = """() => {
  const faults = [], width = document.documentElement.clientWidth;
  if (document.documentElement.scrollWidth > width) faults.push('the page scrolls sideways');
  const items = '.logo, header nav a, header summary, #add-menu summary, .menu[open] > div';
  for (const item of document.querySelectorAll(items)) {
    if (!item.checkVisibility()) continue;
    const box = item.getBoundingClientRect(), name = item.textContent.trim() || item.ariaLabel;
    if (box.left < 0 || box.right > width) faults.push(name + ' is cut');
    if (box.height < 44 && !item.matches('.logo')) faults.push(name + ' is low');
    for (const x of [box.left + 1, box.right - 1])
      if (!item.contains(document.elementFromPoint(x, box.top + box.height / 2)))
        faults.push(name + ' is covered');
  }
  return faults;
}"""


class LocalHeaderTests(test_browser.BrowserCase):
    sections = ["Archive", "Fridge", "Equipment"]
    menus = ["Add roll"]

    def menu(self, name):
        selector = {"Add roll": "#add-menu", "Settings": "#settings-menu"}[name]
        return self.page.locator(selector)

    def open_archive(self):
        self.page.goto(self.url, wait_until="networkidle")

    def test_it_fits_every_page_at_every_width(self):
        stock.add(self.conn, "HP5", 2)
        roll = self.roll(status="archived")
        pages = ["", "fridge", "equipment", "new", "add", roll, "camera/F3"]
        for page in pages:
            self.page.goto("about:blank")
            self.page.goto(self.url + "#" + page, wait_until="networkidle")
            expect(self.page.locator("header nav a")).to_have_text(self.sections)
            for width in WIDTHS:
                with self.subTest(page=page, width=width):
                    self.page.set_viewport_size(dict(width=width, height=800))
                    self.page.evaluate("scrollTo(0, 0)")
                    self.assertEqual(self.page.evaluate(FAULTS), [])

    def test_the_menus_open_inside_the_screen(self):
        self.open_archive()
        for width in WIDTHS:
            self.page.set_viewport_size(dict(width=width, height=800))
            for name in self.menus:
                with self.subTest(name, width=width):
                    self.menu(name).locator("summary").click()
                    expect(self.menu(name).locator("> div")).to_be_visible()
                    # The open menu may cover the page below it, but is whole itself.
                    faults = self.page.evaluate(FAULTS)
                    self.assertEqual([f for f in faults if "covered" not in f], [])
                    self.page.keyboard.press("Escape")

    def test_the_menus_close(self):
        self.open_archive()
        for name in self.menus:
            menu = self.menu(name)
            summary, items = menu.locator("summary"), menu.locator("> div")
            with self.subTest(name, by="Escape"):
                summary.focus()
                self.page.keyboard.press("Enter")
                self.page.keyboard.press("Tab")
                expect(items.locator("a, button").first).to_be_focused()
                self.page.keyboard.press("Escape")
                expect(items).to_be_hidden()
                expect(summary).to_be_focused()
            with self.subTest(name, by="a click elsewhere"):
                summary.click()
                expect(items).to_be_visible()
                self.page.mouse.click(5, 500)
                expect(items).to_be_hidden()
            with self.subTest(name, by="Tab out of it"):
                summary.click()
                self.page.keyboard.press("Shift+Tab")
                expect(items).to_be_hidden()

    def test_add_roll_has_both_ways_and_is_only_in_the_archive(self):
        for title in ("Load into camera", "Import scans"):
            with self.subTest(title):
                self.open_archive()
                self.menu("Add roll").locator("summary").click()
                self.menu("Add roll").get_by_role("link", name=title).click()
                expect(self.page.locator("h1:visible")).to_have_text(title)
                expect(self.menu("Add roll")).to_be_hidden()
        self.page.locator("header").get_by_role("link", name="Archive").click()
        expect(self.menu("Add roll").locator("> div")).to_be_hidden()

    def test_the_section_is_marked(self):
        archived = self.roll(status="archived")
        loaded = self.roll(name="Oslo")
        cases = [
            ("", "Archive", "page"),
            ("new", "Archive", "true"),
            ("add", "Archive", "true"),
            (archived, "Archive", "true"),
            ("fridge", "Fridge", "page"),
            (loaded, "Fridge", "true"),
            ("equipment", "Equipment", "page"),
            ("camera/F3", "Equipment", "true"),
        ]
        current = self.page.locator("header nav a[aria-current]")
        self.open_archive()
        for page, section, kind in cases:
            with self.subTest(page):
                self.page.goto(self.url + "#" + page)
                expect(current).to_have_text([section])
                expect(current).to_have_attribute("aria-current", kind)
        with self.subTest("a roll that moves to the other section"):
            self.show(archived).locator("summary").click()
            self.page.locator("#detail [data-to=processing]").click()
            expect(current).to_have_text(["Fridge"])

    def test_only_one_section_is_bright_after_a_tap(self):
        """A touch screen keeps the hover on the link of the last tap."""
        self.page = self.open_page(
            viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
        )
        self.open_archive()
        links = self.page.locator("header nav a")
        links.get_by_text("Equipment").tap()
        expect(links.get_by_text("Equipment")).to_have_attribute("aria-current", "page")
        self.page.go_back()
        expect(links.get_by_text("Archive")).to_have_attribute("aria-current", "page")
        colors = links.evaluate_all("all => all.map((a) => getComputedStyle(a).color)")
        self.assertNotEqual(colors[0], colors[1])
        self.assertEqual(colors[1], colors[2])

    def test_settings(self):
        """Nothing to sign out of, so the menu would be empty."""
        self.open_archive()
        expect(self.menu("Settings")).to_be_hidden()


class SettingsEventTests(test_browser.ServerUploadCase):
    """The page reports the menu to Roll; what Roll passes on is in test_analytics."""

    def opened(self, analytics):
        def answer(route):
            data = route.fetch().json() | {"analytics": analytics}
            route.fulfill(json=data)

        events = []

        def usage(route):
            events.append(route.request.post_data_json)
            route.fulfill(json={})

        self.page.route("**/api/rolls", answer)
        self.page.route("**/api/usage", usage)
        self.page.goto(self.url, wait_until="networkidle")
        # The browser reports quick changes of a menu as one, so wait for each report.
        self.page.evaluate(
            """() => {
              window.toggles = 0;
              document.querySelector('#settings-menu')
                .addEventListener('toggle', () => window.toggles++);
            }"""
        )
        summary = self.page.locator("#settings-menu summary")
        self.assertEqual(events, [], "loading the page is not an opening")
        # Each way opens the menu and closes it.
        ways = [summary.click] * 2 + [summary.tap] * 2
        ways += [lambda: summary.press("Enter"), lambda: summary.press("Escape")]
        for count, act in enumerate(ways, 1):
            act()
            self.page.wait_for_function("count => toggles === count", arg=count)
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(200)
        return events

    def test_each_opening_is_reported_once_and_only_with_consent(self):
        for analytics, times in (("on", 3), ("ask", 0), ("off", 0), (None, 0)):
            with self.subTest(analytics):
                self.page = self.open_page(has_touch=True)
                self.assertEqual(
                    self.opened(analytics), [dict(event="settings_menu_opened")] * times
                )


class ServerHeaderTests(test_browser.ServerUploadCase, LocalHeaderTests):
    menus = ["Add roll", "Settings"]

    def test_settings(self):
        self.page = self.open_page(
            viewport={"width": 320, "height": 640}, has_touch=True, is_mobile=True
        )
        self.open_archive()
        summary = self.menu("Settings").locator("summary")
        expect(summary).to_have_accessible_name("Settings")
        expect(summary).to_have_attribute("title", "Settings")
        items = self.menu("Settings").locator("> div").locator("a, button")
        summary.tap()
        expect(items).to_have_text(["Sign out"])
        items.tap()
        expect(self.page).to_have_url(self.url + "login")
        self.page.goto(self.url)
        expect(self.page).to_have_url(self.url + "login")
