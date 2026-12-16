"""Roti Count: a simple calorie tracker for adults, with Pakistani household portions."""
import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from groq import Groq

DB = "calories.db"
MEALS = ["Breakfast", "Lunch", "Dinner", "Snacks"]
ACTIVITY = {
    "Sedentary (desk work, little exercise)": 1.2,
    "Light (exercise 1-3 days a week)": 1.375,
    "Moderate (exercise 3-5 days a week)": 1.55,
    "Very active (exercise 6-7 days a week)": 1.725,
    "Extra active (physical job or athlete)": 1.9,
}
GOALS = {"Maintain weight": 0, "Gradual weight loss": -400, "Gradual weight gain": 300}
MIN_KCAL = {"Female": 1200, "Male": 1500}

# name | portion | kcal | protein g | carbs g | fat g   (typical home-style estimates)
FOOD_TABLE = """
Roti / chapati|1 medium (40 g flour)|140|4.5|28|1
Tandoori naan|1 piece (100 g)|290|9|55|4
Plain paratha|1 medium|260|5|32|12
Aloo paratha|1 medium|320|6|42|14
Puri|1 piece|120|2|13|7
Double roti (bread)|1 slice|70|2.5|13|1
Boiled rice (chawal)|1 cup cooked|205|4|45|0.5
Chicken biryani|1 plate (350 g)|550|25|65|21
Beef / mutton biryani|1 plate (350 g)|620|27|63|29
Chicken pulao|1 plate (300 g)|450|20|58|15
Vegetable pulao|1 plate (250 g)|350|7|55|11
Khichdi|1 bowl (250 g)|280|10|45|7
Daal chana|1 katori (200 g)|240|12|32|7
Daal masoor|1 katori (200 g)|180|11|25|4
Daal moong|1 katori (200 g)|170|11|24|4
Daal mash|1 katori (200 g)|260|13|30|10
Chana (chickpea) curry|1 katori (200 g)|270|12|34|10
Lobia curry|1 katori (200 g)|230|12|32|6
Chicken salan|2 pieces + gravy (200 g)|300|27|6|19
Mutton salan|1 katori (200 g)|380|28|5|28
Beef salan|1 katori (200 g)|360|29|5|25
Chicken karahi|1 serving (200 g)|370|30|6|25
Chicken korma|1 katori (200 g)|400|26|8|29
Nihari|1 bowl (250 g)|450|32|10|31
Haleem|1 bowl (250 g)|400|26|38|16
Keema|1 katori (150 g)|330|24|6|23
Seekh kebab|1 piece|150|11|3|10
Shami kebab|1 piece|130|9|8|7
Chicken tikka|1 leg/breast piece|250|33|3|11
Fried fish|1 piece (100 g)|230|20|8|13
Aloo gosht|1 bowl (250 g)|380|23|18|24
Mixed sabzi|1 katori (150 g)|150|3|14|9
Aloo bhujia|1 katori (150 g)|200|3|27|9
Bhindi|1 katori (150 g)|160|3|12|11
Saag|1 katori (200 g)|220|7|14|15
Boiled egg|1 large|75|6|0.5|5
Fried egg / omelette|1 egg|120|6|1|10
Dahi (plain yogurt)|1 katori (150 g)|95|5|7|5
Raita|1/2 cup|60|3|5|3
Milk (whole)|1 glass (250 ml)|155|8|12|8
Lassi (sweet)|1 glass (250 ml)|220|7|32|7
Chai with milk and sugar|1 cup (180 ml)|100|3|13|4
Chai without sugar|1 cup (180 ml)|60|3|5|3
Kachumber salad|1 plate|40|2|8|0
Banana|1 medium|105|1|27|0.4
Apple|1 medium|95|0.5|25|0.3
Mango|1 cup sliced|100|1.4|25|0.6
Dates (khajoor)|2 pieces|45|0.4|12|0
Samosa (aloo)|1 medium|260|4|30|14
Pakora|4 pieces|220|5|20|14
Rusk|1 piece|45|1|7|1.5
Biscuits|2 pieces|100|1.5|14|4
Gulab jamun|1 piece|175|2|25|8
Kheer|1 katori (150 g)|220|6|33|7
Sooji halwa|1/2 cup|300|3|40|15
Soft drink|1 glass (250 ml)|105|0|27|0
"""
FOODS = {}
for row in FOOD_TABLE.strip().splitlines():
    name, portion, kcal, p, c, f = row.split("|")
    FOODS[name] = dict(portion=portion, kcal=float(kcal), p=float(p), c=float(c), f=float(f))


# ---------- Storage ----------
def db():
    con = sqlite3.connect(DB, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS users (name TEXT PRIMARY KEY, salt BLOB, pin BLOB, data TEXT)")
    return con


def hash_pin(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, 200_000)


def empty_data():
    return {"profile": None, "custom": {}, "logs": {}}


def login(name, pin):
    """Open an account, creating it if the name is new. Returns False on a wrong PIN."""
    con = db()
    with con:
        row = con.execute("SELECT salt, pin FROM users WHERE name=?", (name,)).fetchone()
        if row is None:
            salt = os.urandom(16)
            con.execute("INSERT INTO users VALUES (?,?,?,?)",
                        (name, salt, hash_pin(pin, salt), json.dumps(empty_data())))
    con.close()
    return row is None or hash_pin(pin, row[0]) == row[1]


def load(user):
    con = db()
    row = con.execute("SELECT data FROM users WHERE name=?", (user,)).fetchone()
    con.close()
    return json.loads(row[0]) if row else None


def save(user, data):
    con = db()
    with con:
        con.execute("UPDATE users SET data=? WHERE name=?", (json.dumps(data), user))
    con.close()


# ---------- Calculations ----------
def targets(pr):
    """Mifflin-St Jeor BMR x activity factor, adjusted for goal, with safety limits."""
    if pr["age"] < 18 or pr.get("pregnant") or pr.get("breastfeeding"):
        return None
    w, h, a = pr["weight"], pr["height"], pr["age"]
    const = 5 if pr["sex"] == "Male" else -161
    bmr = 10 * w + 6.25 * h - 5 * a + const
    factor = ACTIVITY[pr["activity"]]
    tdee = bmr * factor
    bmi = w / (h / 100) ** 2
    change = GOALS[pr["goal"]]
    notes = []
    if change < 0 and bmi < 18.5:
        change = 0
        notes.append("Your BMI is below 18.5, so no weight-loss target is set. Please see a dietitian.")
    floor = MIN_KCAL[pr["sex"]]
    kcal = round(max(tdee + change, floor))
    if tdee + change < floor:
        notes.append(f"Target raised to the safe minimum of {floor} kcal.")
    steps = (
        f"**1. BMR** = 10 × {w} kg + 6.25 × {h} cm − 5 × {a} years "
        f"{'+ 5' if const > 0 else '− 161'} = **{bmr:.0f} kcal**\n\n"
        f"**2. Daily energy use** = {bmr:.0f} × {factor} (activity) = **{tdee:.0f} kcal**\n\n"
        f"**3. Goal adjustment** = {tdee:.0f} {'+' if change >= 0 else '−'} {abs(change)} "
        f"= {tdee + change:.0f} kcal\n\n"
        f"**4. Final target** (never below {floor}) = **{kcal} kcal**\n\n"
        "**Macros:** protein 20% (÷ 4), carbs 50% (÷ 4), fat 30% (÷ 9) to convert kcal into grams."
    )
    return dict(kcal=kcal, p=round(kcal * .20 / 4), c=round(kcal * .50 / 4),
                f=round(kcal * .30 / 9), steps=steps, notes=notes)


def totals(entries):
    return {k: sum(e[k] * e["servings"] for e in entries) for k in ("kcal", "p", "c", "f")}


# ---------- AI ----------
def secret(key, default=None):
    try:
        return st.secrets[key]
    except Exception:
        return os.getenv(key, default)


def meal_ideas(left, eaten):
    prompt = (
        f"Suggest 3 simple Pakistani home meal or snack ideas for an adult with about "
        f"{left['kcal']:.0f} kcal and {max(left['p'], 0):.0f} g protein left today. "
        f"Already eaten: {', '.join(eaten) or 'nothing yet'}. "
        "Use household portions (roti, katori, cup). Keep it under 120 words. "
        "Do not give medical advice or suggest skipping meals."
    )
    reply = Groq(api_key=secret("GROQ_API_KEY")).chat.completions.create(
        model=secret("GROQ_MODEL", "openai/gpt-oss-120b"),
        messages=[{"role": "user", "content": prompt}],
        max_completion_tokens=1500,
        reasoning_effort="low",
    )
    return reply.choices[0].message.content


# ---------- Pages ----------
def today_page(data, today):
    profile = data["profile"]
    if not profile:
        st.info("Start in the **Profile** tab to get your daily target.")
        return
    entries = data["logs"].get(today.isoformat(), [])
    eaten = totals(entries)
    goal = targets(profile)
    if goal is None:
        st.warning("No calorie target is shown for people under 18, or during pregnancy or "
                   "breastfeeding. Please ask a registered dietitian or doctor.")
        return

    left = {k: goal[k] - eaten[k] for k in eaten}
    a, b, c = st.columns(3)
    a.metric("Target", f"{goal['kcal']} kcal")
    b.metric("Eaten", f"{eaten['kcal']:.0f} kcal")
    c.metric("Remaining" if left["kcal"] >= 0 else "Over", f"{abs(left['kcal']):.0f} kcal")
    st.progress(min(eaten["kcal"] / goal["kcal"], 1.0))
    for key, label in (("p", "Protein"), ("c", "Carbs"), ("f", "Fat")):
        st.progress(min(eaten[key] / goal[key], 1.0), text=f"{label}: {eaten[key]:.0f} of {goal[key]} g")
    for note in goal["notes"]:
        st.warning(note)
    with st.expander("How is my target calculated?"):
        st.markdown(goal["steps"])

    st.subheader("Last 7 days")
    days = [today - timedelta(days=i) for i in range(6, -1, -1)]
    values = [totals(data["logs"].get(d.isoformat(), []))["kcal"] for d in days]
    chart = pd.DataFrame({"Eaten": values, "Target": goal["kcal"]},
                         index=[d.strftime("%m-%d %a") for d in days])
    st.bar_chart(chart, stack=False)
    logged = [v for v in values if v]
    if logged:
        st.caption(f"Average on logged days: {sum(logged) / len(logged):.0f} kcal")

    st.subheader("Meal ideas")
    if not secret("GROQ_API_KEY"):
        st.caption("Add GROQ_API_KEY in Streamlit secrets to turn this on.")
    elif left["kcal"] < 100:
        st.caption("You have reached about your target for today.")
    elif st.button("Suggest what to eat", type="primary", use_container_width=True):
        try:
            with st.spinner("Thinking..."):
                st.markdown(meal_ideas(left, [e["food"] for e in entries]))
            st.caption("AI suggestions can be wrong. Log foods to get the app's own estimate.")
        except Exception as error:
            st.error(f"Could not get ideas right now ({type(error).__name__}). Please try again later.")


def log_page(user, data, today):
    day = st.date_input("Date", today, max_value=today).isoformat()
    foods = {**FOODS, **data["custom"]}
    entries = data["logs"].setdefault(day, [])

    st.subheader("Add food")
    meal = st.radio("Meal", MEALS, horizontal=True)
    name = st.selectbox("Food (type to search)", list(foods))
    food = foods[name]
    servings = st.number_input(f"How many × {food['portion']}", 0.25, 20.0, 1.0, 0.25)
    st.caption(f"{food['kcal'] * servings:.0f} kcal · protein {food['p'] * servings:.1f} g · "
               f"carbs {food['c'] * servings:.1f} g · fat {food['f'] * servings:.1f} g")
    if st.button("Add to log", type="primary", use_container_width=True):
        entries.append({**food, "id": uuid.uuid4().hex, "food": name, "meal": meal, "servings": servings})
        save(user, data)
        st.rerun()

    for m in MEALS:
        rows = [e for e in entries if e["meal"] == m]
        st.subheader(f"{m}: {totals(rows)['kcal']:.0f} kcal")
        for e in rows:
            with st.expander(f"{e['food']} × {e['servings']:g}: {e['kcal'] * e['servings']:.0f} kcal"):
                new_meal = st.selectbox("Meal", MEALS, MEALS.index(m), key=f"m{e['id']}")
                new_qty = st.number_input(f"Portions ({e['portion']})", 0.25, 20.0,
                                          float(e["servings"]), 0.25, key=f"q{e['id']}")
                left, right = st.columns(2)
                if left.button("Save changes", key=f"s{e['id']}", use_container_width=True):
                    e.update(meal=new_meal, servings=new_qty)
                    save(user, data)
                    st.rerun()
                if right.button("Delete", key=f"d{e['id']}", use_container_width=True):
                    entries.remove(e)
                    save(user, data)
                    st.rerun()


def custom_page(user, data):
    st.subheader("Add your own food")
    name = st.text_input("Food name").strip()
    portion = st.text_input("Portion", "1 serving").strip()
    kcal = st.number_input("Calories (kcal) per portion", 0.0, 3000.0, 0.0, 10.0)
    cols = st.columns(3)
    p = cols[0].number_input("Protein (g)", 0.0, 300.0, 0.0, 1.0)
    c = cols[1].number_input("Carbs (g)", 0.0, 500.0, 0.0, 1.0)
    f = cols[2].number_input("Fat (g)", 0.0, 300.0, 0.0, 1.0)
    st.caption("Saving with the same name as one of your foods updates it.")
    if st.button("Save food", type="primary", use_container_width=True):
        if not name or not portion:
            st.error("Enter a food name and portion.")
        elif name.lower() in (n.lower() for n in FOODS):
            st.error("That name is already in the built-in list. Try e.g. 'Ammi's " + name + "'.")
        else:
            data["custom"][name] = dict(portion=portion, kcal=kcal, p=p, c=c, f=f)
            save(user, data)
            st.success(f"Saved {name}.")
    if data["custom"]:
        st.dataframe(pd.DataFrame(data["custom"]).T, use_container_width=True)
        doomed = st.selectbox("Remove a food", list(data["custom"]))
        if st.button("Remove food"):
            del data["custom"][doomed]
            save(user, data)
            st.rerun()


def profile_page(user, data):
    pr = data["profile"] or {"age": 30, "sex": "Female", "height": 162.0, "weight": 65.0,
                             "activity": list(ACTIVITY)[0], "goal": list(GOALS)[0]}
    age = st.number_input("Age", 5, 100, int(pr["age"]))
    sex = st.radio("Sex", list(MIN_KCAL), list(MIN_KCAL).index(pr["sex"]), horizontal=True)
    pregnant = breastfeeding = False
    if sex == "Female":
        pregnant = st.checkbox("I am pregnant", pr.get("pregnant", False))
        breastfeeding = st.checkbox("I am breastfeeding", pr.get("breastfeeding", False))
    if st.radio("Height unit", ["cm", "ft / inch"], horizontal=True) == "cm":
        height = st.number_input("Height (cm)", 100.0, 230.0, float(pr["height"]), 0.5)
    else:
        feet, inches = divmod(round(pr["height"] / 2.54), 12)
        a, b = st.columns(2)
        feet = a.number_input("Feet", 3, 7, min(max(int(feet), 3), 7))
        inches = b.number_input("Inches", 0, 11, int(inches))
        height = round((feet * 12 + inches) * 2.54, 1)
    weight = st.number_input("Weight (kg)", 30.0, 300.0, float(pr["weight"]), 0.5)
    activity = st.selectbox("Activity level", list(ACTIVITY), list(ACTIVITY).index(pr["activity"]))
    goal = st.selectbox("Goal", list(GOALS), list(GOALS).index(pr["goal"]))
    if st.button("Save profile", type="primary", use_container_width=True):
        data["profile"] = dict(age=age, sex=sex, height=height, weight=weight, activity=activity,
                               goal=goal, pregnant=pregnant, breastfeeding=breastfeeding)
        save(user, data)
        st.rerun()

    st.subheader("Backup")
    st.download_button("Download my data", json.dumps(data, indent=2), "my_calories.json",
                       "application/json", use_container_width=True)
    upload = st.file_uploader("Restore from a backup file", type="json")
    if upload and st.button("Restore (replaces current data)"):
        try:
            restored = json.load(upload)
            if not all(k in restored for k in empty_data()):
                raise ValueError
            save(user, restored)
            st.rerun()
        except ValueError:
            st.error("This is not a valid backup file.")


def main():
    st.set_page_config(page_title="Roti Count", page_icon="🫓")
    # Colours come from Streamlit's theme, so light and dark mode both work.
    st.markdown("""<style>
    .stButton button, .stDownloadButton button {min-height:3.2rem; border-radius:14px; font-weight:600}
    button[kind="primary"] {background:#0f766e; border-color:#0f766e; color:white}
    [data-testid="stMetric"] {border:2px solid #0f766e; border-radius:14px; padding:.7rem}
    </style>""", unsafe_allow_html=True)
    st.title("🫓 Roti Count")

    user = st.session_state.get("user")
    data = load(user) if user else None
    if data is None:
        st.write("Track your daily food in roti, katori and cup portions.")
        name = st.text_input("Your username").strip().lower()
        pin = st.text_input("PIN (at least 4 characters)", type="password")
        st.caption("A new username creates a new account. Remember your PIN.")
        if st.button("Open my tracker", type="primary", use_container_width=True):
            if not name or len(pin) < 4:
                st.error("Enter a username and a PIN of at least 4 characters.")
            elif login(name, pin):
                st.session_state.user = name
                st.rerun()
            else:
                st.error("Wrong PIN, or that username is taken.")
        return

    today = datetime.now(ZoneInfo("Asia/Karachi")).date()
    st.sidebar.write(f"Signed in as **{user}**")
    st.sidebar.caption("Light or dark: menu (⋮) → Settings → theme.")
    if st.sidebar.button("Sign out"):
        st.session_state.clear()
        st.rerun()

    tabs = st.tabs(["Today", "Food log", "My foods", "Profile"])
    with tabs[0]:
        today_page(data, today)
    with tabs[1]:
        log_page(user, data, today)
    with tabs[2]:
        custom_page(user, data)
    with tabs[3]:
        profile_page(user, data)
    st.caption("Food values are estimates: oil, recipe and portion size change them. Not medical advice.")


main()
