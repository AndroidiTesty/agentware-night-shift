"""Zone names a small firm meets outside the US abbreviations: German MEZ/MESZ, "UK time",
the long English names. A bare "UK" is the country, not a zone."""
from datetime import datetime

import pytest

from desk.checks import text_zones
from desk.regional import zones_in


@pytest.mark.parametrize("text, name, std, dst", [
    ("Einreichung bis 15. März 2027, 12:00 MEZ", "MEZ", 1, None),
    ("Abgabe am 3. Juli 2027 um 10:00 MESZ", "MESZ", 2, None),
    ("Applications close at 17:00 UK time on 2 May 2027", "UK time", 0, 1),
    ("Portal closes 23:59 UK local time", "UK local time", 0, 1),
    ("Webinar at 16:00 British time", "British time", 0, 1),
    ("Q&A at 11:00 Eastern Time", "Eastern Time", -5, -4),
    ("Ends 9:00 Pacific Time", "Pacific Time", -8, -7),
    ("Frist 14:00 Mitteleuropäische Zeit", "Mitteleuropäische Zeit", 1, None),
    ("Opens 08:00 Central European Standard Time", "Central European Standard Time", 1, None),
])
def test_zone_names_are_read(text, name, std, dst):
    z = [z for z in zones_in(text) if z.name == name]
    assert z and z[0].std == std and z[0].dst == dst
    assert any(n == name for n, _ in text_zones(text))


def test_uk_time_follows_uk_summer_time():
    z = next(z for z in zones_in("17:00 UK time") if z.name == "UK time")
    assert z.offset_on(datetime(2027, 1, 15, 17, 0)) == 0
    assert z.offset_on(datetime(2027, 7, 15, 17, 0)) == 1


@pytest.mark.parametrize("text", [
    "Open to applicants based in the UK.",
    "A UK registered charity may apply; UK and EU partners welcome.",
    "The British Council funds local time-limited projects.",
])
def test_the_country_is_not_a_zone(text):
    assert zones_in(text) == [] and text_zones(text) == []
