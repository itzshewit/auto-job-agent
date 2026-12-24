"""Form analyzer + Playwright fill test on a mock HTML form (DRY_RUN style).

Verifies extract_form_fields finds inputs/selects/file inputs and that the
common fillers populate them correctly.
"""

import pytest

pytest.importorskip("playwright")

from playwright.async_api import async_playwright

from applier.form_analyzer import extract_form_fields
from applier.engine import unanswered_required_fields
from applier.handlers._common import fill_field

MOCK_HTML = """
<html><body>
<form>
  <label for="first_name">First Name</label>
  <input id="first_name" name="first_name" type="text" required>

  <label for="email">Email</label>
  <input id="email" name="email" type="email" required>

  <label for="country">Country</label>
  <select id="country" name="country" required>
    <option value="">Select…</option>
    <option>Ethiopia</option>
    <option>Kenya</option>
  </select>

  <label for="resume">Resume</label>
  <input id="resume" name="resume" type="file">

  <label><input type="radio" name="auth" value="yes"> Authorized to work</label>
  <label><input type="radio" name="auth" value="no"> Need sponsorship</label>
</form>
</body></html>
"""


@pytest.fixture
async def page():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        pg = await browser.new_page()
        await pg.set_content(MOCK_HTML)
        yield pg
        await browser.close()


@pytest.mark.asyncio
async def test_extract_fields(page):
    fields = await extract_form_fields(page)
    ids = {f.field_id for f in fields}
    assert "first_name" in ids
    assert "email" in ids
    assert "country" in ids
    assert "resume" in ids
    by_id = {f.field_id: f for f in fields}
    assert by_id["country"].field_type == "select"
    assert "Ethiopia" in by_id["country"].options
    assert by_id["resume"].field_type == "file"


@pytest.mark.asyncio
async def test_fill_text_and_select(page):
    fields = await extract_form_fields(page)
    by_id = {f.field_id: f for f in fields}

    assert await fill_field(page, by_id["first_name"], "Amina")
    assert await fill_field(page, by_id["email"], "amina@example.com")
    assert await fill_field(page, by_id["country"], "Ethiopia")

    assert await page.input_value("#first_name") == "Amina"
    assert await page.input_value("#email") == "amina@example.com"
    assert await page.input_value("#country") == "Ethiopia"


@pytest.mark.asyncio
async def test_radio_group(page):
    fields = await extract_form_fields(page)
    grp = next(f for f in fields if f.field_type == "radio")
    ok = await fill_field(page, grp, "yes")
    assert ok
    assert await page.locator("input[name='auth'][value='yes']").is_checked()


@pytest.mark.asyncio
async def test_unknown_required_question_needs_manual_review(page):
    await page.set_content(MOCK_HTML.replace(
        "</form>",
        '<label for="attest">I agree to the contractual terms</label><select id="attest" required><option>Yes</option><option>No</option></select></form>',
    ))
    fields = await extract_form_fields(page)
    missing = unanswered_required_fields(
        fields, {"first_name": "Amina", "email": "amina@example.com", "country": "Ethiopia"}, ""
    )
    assert any("contractual" in item.lower() for item in missing)
