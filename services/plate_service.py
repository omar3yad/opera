import re
import unicodedata

from sqlalchemy import and_, false, func, or_

# Letters that people type in several forms, and that the camera reads as one of them.
_SAME_LETTER = {"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ی": "ي", "ھ": "ه", "ہ": "ه", "ة": "ه", "ک": "ك"}
_SPACED_DIGITS = re.compile(r"(?<!\d)\d(?: \d)+(?!\d)")


class PlateService:
    # Translation table mapping Eastern Arabic-Indic digits to Western digits
    _DIGIT_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

    def normalize(self, plate: str) -> str:
        """Strips whitespace, converts Eastern digits to Western, and collapses spaces.
        
        Does not raise on empty string.
        """
        if not plate:
            return ""
        # Strip leading/trailing whitespace
        s = plate.strip()
        # Translate Eastern Arabic-Indic digits
        s = s.translate(self._DIGIT_MAP)
        # Collapse multiple spaces to single space
        s = re.sub(r"\s+", " ", s)
        return s

    def validate(self, plate: str) -> bool:
        """Normalizes the plate and validates it against the Egyptian format.
        
        Egyptian format: 1-3 Arabic letters followed by 1-4 Western digits, space-separated.
        """
        normalized = self.normalize(plate)
        # Pattern: 1 to 3 Arabic letters (optionally space-separated), a single space, and 1 to 4 Western digits
        pattern = r"^[\u0600-\u06FF](\s?[\u0600-\u06FF]){0,2} \d{1,4}$"
        return bool(re.match(pattern, normalized))

    def search_normalized(self, plate: str) -> str:
        """Normalizes the plate and strips all diacritics/combining marks.
        
        Used for DB search comparison only.
        """
        normalized = self.normalize(plate)
        # Decompose using NFKD normalization
        decomposed = unicodedata.normalize("NFKD", normalized)
        # Filter out combining marks (category 'Mn')
        stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
        return stripped

    def from_camera(self, plate: str) -> str:
        """The camera reads every character right to left, so the digits of plate 9271
        arrive as "1 7 2 9". Returns them in the real order, joined ("ق أ 9271")."""
        return _SPACED_DIGITS.sub(lambda m: m.group()[::-1].replace(" ", ""), self.normalize(plate))

    @staticmethod
    def _letters(text: str) -> str:
        return "".join(_SAME_LETTER.get(c, c) for c in text)

    def canonical(self, plate: str) -> str:
        """One form for the same plate however it was stored or typed."""
        return self._letters(self.from_camera(plate)).replace(" ", "")

    def matches(self, column, term: str):
        """SQL condition: the plate contains what was typed. Spaces and letter forms
        don't matter. Digits are typed as read on the plate; rows saved before
        from_camera() hold them reversed and spaced ("1 7 2 9"), so both are tried."""
        text = "".join(c for c in self.normalize(term) if c.isalnum() or c == " ")
        parts = re.findall(r"\d(?: ?\d)*|[^\d ](?: ?[^\d ])*", text)
        if not parts:
            return false()
        letters = func.replace(column, " ", "")
        for form, base in _SAME_LETTER.items():
            letters = func.replace(letters, form, base)
        conditions = []
        for part in parts:
            compact = part.replace(" ", "")
            if compact.isdigit():
                forms = {compact, " ".join(reversed(compact))}
                if " " in part:
                    forms.add(part)   # copied from an old row on the screen
                conditions.append(or_(*[column.like(f"%{f}%") for f in sorted(forms)]))
            else:
                conditions.append(letters.like(f"%{self._letters(compact)}%"))
        return and_(*conditions)

__all__ = ["PlateService"]
