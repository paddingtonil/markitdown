#!/usr/bin/env python3
"""Tests for engine/font_learning.py: learning a font's code-to-letter table
from OCR text. Usage: build/python-runtime/bin/python3 tests/font_learning_test.py"""
import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import font_learning as fl  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


CORPUS = """
מבחן המיצ"ב במדע וטכנולוגיה לכיתה ה' הועבר השנה בבתי הספר במסגרת המיצ"ב החיצוני והוא מוגש לכם לצורך שימוש פנים בית ספרי.
המבחן פותח בידי הרשות הארצית למדידה והערכה בחינוך בליווי ועדת היגוי שכללה את הממונה על הוראת המקצוע מפקחים ומדריכים מורים נציגי אקדמיה ונציגי מגזרים שונים.
נושאי המבחן והמיומנויות הנבדקות בו משקפים את תכנית הלימודים לבית הספר היסודי ומתאימים לחומר הנלמד עד סוף כיתה ה.
בדיקת המיומנויות ובכלל זה מיומנויות חשיבה מסדר גבוה נעשית בהקשר של נושאי הלימוד המרכזיים בתכנית הלימודים.
אפשר להשתמש בו כתחליף למבחן מסכם כאשר בדיקת המחברות ניתוח התוצאות והלמידה של התוצאות ייעשו על ידי צוות בית הספר.
מטרת המיצ"ב הפנימי היא לספק משוב מידי שיסייע לקידום הלמידה של התלמידים להתריע על תלמידים שאינם שולטים בתכנים ובמיומנויות הנדרשים.
שימוש במבחני המיצ"ב לצרכים פנימיים יכול להיות מנוף לצמיחה ולשיפור בהקשר של הוראה ולמידה בכיתה ובבית הספר.
המחוון מאפשר לבדוק את התשובות של התלמידים ולזהות קשיים בעיות ותפיסות שגויות של מושגים ושל תהליכים.
השאלה הבאה בודקת האם התלמיד יודע לזהות את מרכיבי המעגל החשמלי ולדעת כי האמפרמטר הוא מכשיר המודד זרם חשמלי.
חומרים ואנרגיה עולם מעשה ידי אדם כדור הארץ והיקום עולם היצורים החיים מערכות אקולוגיות ואיכות הסביבה.
האדם התנהגותו בריאותו ואיכות חייו שלד ושרירים העור נשימה מבנים ומערכות בגוף האדם.
הכרת חומרים תכונותיהם מיונם והשימושים בהם שינויים בחומר מצבי צבירה המים משנים את מצב צבירתם.
חומרי דלק כמקורות אנרגיה הפקה ועיבוד של חומרי דלק בעירה חשמל בשירות האדם מעגל חשמלי.
צמחים תנאים הכרחיים לגידולם חלקי הצמח תפקידיהם והשימושים בהם מחזוריות בחיי הצמח בעלי חיים.
יצורים חיים המותאמים לסביבתם קשרי גומלין בין יצורים חיים שרשרת המזון גודל האוכלוסיות הדברה ביולוגית.
תלמידים נדרשים להבין מהטקסט מהי הדברה ולהביע דעה מנומקת על עדיפותה של אחת השיטות לפתרון הבעיה.
ציון המבחן מחושב לפי מספר התשובות הנכונות בכל נושא ובכל רמת חשיבה ומושווה לנתוני קבוצות ההשוואה.
המורה יכול להשתמש בממצאים כדי לתכנן את ההוראה הבאה לקבוע קבוצות עבודה ולהתאים משימות לכל תלמיד.
פעילות מעבדה חקר ניסוי תצפית מדידה השוואה מסקנה הסבר חיזוי שאלת חקר משתנה תלוי ומשתנה בלתי תלוי.
טמפרטורת הרתיחה של המים היא מאה מעלות צלזיוס והתאדות מתרחשת בכל טמפרטורה מעל נקודת הקיפאון.
קרקע סלעים מחזור המים בטבע ירח כוכבי לכת מערכת השמש גלקסיה כוח משיכה תנועה סביב השמש.
"""

LETTERS = "אבגדהוזחטיכלמנסעפצקרשתךםןףץ"
words = [w for w in CORPUS.replace('"', "").replace(".", " ").replace("'", "").split() if w]
vocab = fl.Vocabulary([CORPUS])
check("vocabulary holds the corpus words", "המעגל" in vocab and "חשמלי" in vocab, len(vocab.counts))

# A font whose codes are a shuffled alphabet. The text layer lists letters in
# visual order (a Hebrew word is stored reversed), codes start at 0x104.
rng = random.Random(7)
shuffled = list(LETTERS)
rng.shuffle(shuffled)
code_of = {letter: 0x104 + i for i, letter in enumerate(shuffled)}
true_map = {code: letter for letter, code in code_of.items()}


def tokens_for(texts, repeat=3):
    tokens = Counter()
    for _ in range(repeat):
        for w in texts:
            tokens[tuple(code_of[ch] for ch in reversed(w))] += 1
    return tokens


tokens = tokens_for(words)
learned = fl.solve_font(tokens, vocab)
used = {code_of[ch] for w in words for ch in w}
right = sum(1 for c in used if learned.get(c) == true_map[c])
check("learns at least 90% of the codes in use, none wrong",
      right >= 0.9 * len(used) and all(true_map[c] == l for c, l in learned.items()),
      (right, len(used), {c: (l, true_map[c]) for c, l in learned.items() if true_map[c] != l}))

decodable, hits = fl.agreement(tokens, learned, vocab)
check("learned table decodes most tokens into vocabulary words", decodable >= 0.9 and hits >= 0.98, (decodable, hits))

# The scrambled table, read as written (identity: code -> a different letter),
# fails the same measure -- this is what lets a healthy font be left alone.
wrong = {c: LETTERS[(i + 3) % len(LETTERS)] for i, c in enumerate(sorted(used))}
_, wrong_hits = fl.agreement(tokens, wrong, vocab)
check("a wrong table scores low", wrong_hits < 0.3, wrong_hits)

# Unseen codes are not invented: a code that only occurs in non-vocabulary
# tokens gets no letter.
odd = Counter({(0x300, 0x301, 0x302, 0x303): 40})
check("unknown tokens teach nothing", fl.solve_font(odd, vocab) == {}, fl.solve_font(odd, vocab))

# A final letter stored under a punctuation code: "בגו'" is "בגוף".
PUNCT = 0x21
stored_words = ["בגוף", "סעיף", "משתתף"]
final_tokens = Counter()
for w in stored_words:
    cid_word = [code_of[ch] if ch != "ף" else PUNCT for ch in w]
    final_tokens[tuple(reversed(cid_word))] += 12
stems_known = {code_of[ch]: ch for w in stored_words for ch in w if ch != "ף"}
bigger = fl.Vocabulary([CORPUS + " בגוף סעיף משתתף"])
found = fl.learn_final_letters(final_tokens, bigger, stems_known, {PUNCT})
check("a punctuation code that ends incomplete words becomes a final letter", found.get(PUNCT) == "ף", found)
legit_tokens = Counter({tuple(reversed([code_of[ch] for ch in "מבחן"] + [PUNCT])): 40})
check("real punctuation after complete words is left alone",
      fl.learn_final_letters(legit_tokens, bigger, stems_known | {code_of[ch]: ch for ch in "מבחן"}, {PUNCT}) == {})

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
