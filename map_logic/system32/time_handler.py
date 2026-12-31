import re

import data.constants as c

MINUTES_PER_HOUR = 60
MINUTES_PER_DAY = 24 * MINUTES_PER_HOUR
DAYS_PER_MONTH = 30
MONTHS_PER_YEAR = 12
MONTH_NAMES = ("January", "February", "March", "April", "May", "June",
               "July", "August", "September", "October", "November", "December")


def day_number(date):
    """Read the text from get_date_string as a count of days, or None.

    Negative years are BC. The calendar includes a year 0, shown as 0 AD.
    """
    found = re.match(r"\s*(\d+)\s+([A-Za-z]+),\s*(\d+)\s*(AD|BC)?", str(date or ""))
    if not found or found.group(2) not in MONTH_NAMES:
        return None
    year = int(found.group(3)) * (-1 if found.group(4) == "BC" else 1)
    months = year * MONTHS_PER_YEAR + MONTH_NAMES.index(found.group(2))
    return months * DAYS_PER_MONTH + int(found.group(1))


def _date_text(day, month_index, year):
    return f"{day} {MONTH_NAMES[month_index]}, {abs(year)} {'BC' if year < 0 else 'AD'}"


def date_from_day_number(number):
    """Write a count of days from day_number as the text from get_date_string."""
    months, day = divmod(number - 1, DAYS_PER_MONTH)
    year, month_index = divmod(months, MONTHS_PER_YEAR)
    return _date_text(day + 1, month_index, year)


class TimeHandler:
    def __init__(self, start_year=c.START_YEAR):
        self.day = c.DEFAULT_DAYS_PER_TURN
        self.month_index = 0
        self.year = start_year
        self.total_turns = 0 # Track turns since the scenario started

    def process_time(self, amount=15):
        """Increments the day and handles overflow into months and years."""
        self.day += amount
        self.total_turns += 1
        
        # Check for Month overflow (30 days per month)
        if self.day > DAYS_PER_MONTH:
            added_months = (self.day - 1) // DAYS_PER_MONTH
            self.day = ((self.day - 1) % DAYS_PER_MONTH) + 1
            
            self.month_index += added_months
            
            added_years = self.month_index // MONTHS_PER_YEAR
            self.month_index = self.month_index % MONTHS_PER_YEAR
            
            self.year += added_years

        # Cap the year to 5 digits to prevent calculation/UI freezes
        """if self.year > 99999:
            self.year = 99999"""

        # Round up to the next 15 or 30 day turn increment
        """if self.day <= 15:
            self.day = 15
        else:
            self.day = 30"""

    def get_date_string(self):
        """Returns a formatted string for the UI."""
        return _date_text(self.day, self.month_index, self.year)
