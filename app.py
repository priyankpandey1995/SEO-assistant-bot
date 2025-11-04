# app.py
import streamlit as st
import requests
from bs4 import BeautifulSoup
import re
import json
import pandas as pd
from urllib.parse import urlparse
from io import BytesIO
import datetime
import html
try:
    import extruct
    from w3lib.html import get_base_url
except Exception:
    extruct = None

# Optional: for OpenAI-based rewriting (user supplies key)
try:
    import openai
except Exception:
    openai = None

st.set_page_config(page_title="SEO Fixer Bot", layout="wide")

st.title("SEO Assistant — Page Analyzer & Recommendation Bot")
st.markdown(
    "Paste a URL, upload your consultant rules (JSON) and get a side-by-side Current vs Recommended dashboard + downloadable Excel."
)

# -------------------------
# Helper functions
# -------------------------
def fetch_page(url, timeout=15):
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; SEO-Bot/1.0; +https://example.com/bot)"
    }
    r = requests.get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.text, r.url

def extract_meta_and_headings(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    meta_title = soup.find("title").get_text().strip() if soup.find("title") else ""
    meta_desc_tag = soup.find("meta", attrs={"name":"description"})
    if not meta_desc_tag:
        meta_desc_tag = soup.find("meta", attrs={"name":"Description"}) or soup.find("meta", attrs={"property":"og:description"})
    meta_desc = meta_desc_tag["content"].strip() if meta_desc_tag and meta_desc_tag.get("content") else ""
    # headings
    h1 = soup.find_all("h1")
    h2 = soup.find_all("h2")
    h3 = soup.find_all("h3")
    # images and alt text
    images = []
    for img in soup.find_all("img"):
        src = img.get("src") or ""
        alt = img.get("alt") or ""
        images.append({"src": src, "alt": alt})
    # canonical / slug
    canonical_tag = soup.find("link", rel="canonical")
    canonical = canonical_tag["href"] if canonical_tag and canonical_tag.get("href") else None
    return {
        "meta_title": meta_title,
        "meta_description": meta_desc,
        "h1": [x.get_text().strip() for x in h1],
        "h2": [x.get_text().strip() for x in h2],
        "h3": [x.get_text().strip() for x in h3],
        "images": images,
        "canonical": canonical,
        "raw_html": str(soup)
    }

def extract_schema(html_text, page_url):
    # prefer extruct if available; fallback to searching for <script type="application/ld+json">
    result = None
    if extruct:
        base_url = get_base_url(html_text, page_url)
        data = extruct.extract(html_text, base_url=base_url)
        jsonld = data.get("json-ld", [])
        if jsonld:
            result = jsonld
    if not result:
        # fallback
        soup = BeautifulSoup(html_text, "html.parser")
        scripts = soup.find_all("script", type="application/ld+json")
        parsed = []
        for s in scripts:
            try:
                parsed.append(json.loads(s.string))
            except Exception:
                try:
                    parsed.append(json.loads(s.get_text()))
                except Exception:
                    pass
        result = parsed
    return result or []

def suggest_slug_from_url(url, primary_kw=None, max_words=5):
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    if path:
        slug = path.split("/")[-1]
        # normalize and strip query params if included
        slug = re.sub(r"[^a-zA-Z0-9\-]+", "-", slug).strip("-").lower()
    else:
        slug = ""
    # if slug too long or not keyword-focused and primary_kw provided, create from primary_kw
    if (len(slug.split("-")) < 2 or len(slug.split("-")) > max_words) and primary_kw:
        words = re.findall(r"\w+", primary_kw.lower())
        slug = "-".join(words[:max_words])
    return slug

def title_length_ok(title, max_chars=60):
    return len(title) <= max_chars

def desc_length_ok(desc, max_chars=160):
    return len(desc) <= max_chars

def make_rule_based_suggestions(current, rules, url):
    """
    current: dict from extract_meta_and_headings
    rules: dict loaded from consultant template
    returns: recommendations dict
    """
    recommendations = {}
    primary_kw = rules.get("primary_keyword") or ""
    # Meta title
    current_title = current.get("meta_title", "")
    if not current_title:
        rec_title = rules.get("meta_title_template", "{primary_kw} | {brand}").format(primary_kw=primary_kw, brand=rules.get("brand",""))
    else:
        rec_title = current_title
        # ensure primary_kw present
        if primary_kw and primary_kw.lower() not in rec_title.lower():
            # prefer adding primary kw at start if rules allow
            if rules.get("meta_title_position","start") == "start":
                rec_title = f"{primary_kw} - {rec_title}"
            else:
                rec_title = f"{rec_title} | {primary_kw}"
    # enforce length by trimming (basic)
    if len(rec_title) > rules.get("meta_title_max_chars",60):
        rec_title = rec_title[:rules.get("meta_title_max_chars",60)].rsplit(" ",1)[0]
    # Meta description
    current_desc = current.get("meta_description","")
    if not current_desc:
        rec_desc = rules.get("meta_description_template","{primary_kw} — Learn more at {brand}").format(primary_kw=primary_kw, brand=rules.get("brand",""))
    else:
        rec_desc = current_desc
        if primary_kw and primary_kw.lower() not in rec_desc.lower() and rules.get("enforce_kw_in_desc", False):
            rec_desc = f"{primary_kw}. {rec_desc}"
    if len(rec_desc) > rules.get("meta_description_max_chars",160):
        rec_desc = rec_desc[:rules.get("meta_description_max_chars",160)].rsplit(" ",1)[0] + "..."
    # H1 rules
    h1s = current.get("h1",[])
    rec_h1 = h1s[0] if h1s else primary_kw or ""
    # Ensure single H1: choose or create
    if len(h1s) > 1:
        # pick the one containing keyword or the first
        pick = next((t for t in h1s if primary_kw and primary_kw.lower() in t.lower()), h1s[0])
        rec_h1 = pick
    if primary_kw and primary_kw.lower() not in rec_h1.lower():
        # append primary kw
        rec_h1 = f"{primary_kw} — {rec_h1}" if rec_h1 else primary_kw
    # Headings (H2/H3) suggestions: very simple rule-based addition
    h2s = current.get("h2",[])
    suggested_h2s = h2s[:]
    # if rules provide recommended sections, add them if missing
    required_sections = rules.get("required_h2_sections", [])
    for sec in required_sections:
        if not any(sec.lower() in s.lower() for s in suggested_h2s):
            suggested_h2s.append(sec)
    # Alt texts for images
    images = current.get("images", [])
    imgs_recs = []
    for i,img in enumerate(images):
        alt = img.get("alt","").strip()
        if not alt:
            # create alt text from primary kw + index
            alt_suggestion = (primary_kw + " image") if primary_kw else f"image-{i+1}"
        else:
            alt_suggestion = alt
            # if rule says include keyword in alt, and it's not present:
            if rules.get("enforce_kw_in_alt", False) and primary_kw and primary_kw.lower() not in alt.lower():
                alt_suggestion = f"{alt} - {primary_kw}"
        imgs_recs.append({"src": img.get("src"), "current_alt": alt, "suggested_alt": alt_suggestion})
    # URL slug suggestion
    suggested_slug = suggest_slug_from_url(url, primary_kw=primary_kw, max_words=rules.get("slug_max_words",5))
    # Schema suggestion: check for author/dateModified presence
    schema = current.get("schema", [])
    schema_notes = []
    has_article_schema = False
    for s in schema:
        stype = (s.get("@type") if isinstance(s, dict) else None)
        if stype and "Article" in str(stype):
            has_article_schema = True
            # check for author and dateModified
            if not s.get("author"):
                schema_notes.append("Article schema missing author")
            if not s.get("dateModified"):
                schema_notes.append("Article schema missing dateModified")
    if not has_article_schema and rules.get("require_article_schema", False):
        schema_notes.append("No Article schema detected; recommend adding Article/BlogPosting schema")
    # Collect recommendations
    recommendations["recommended_meta_title"] = rec_title
    recommendations["recommended_meta_description"] = rec_desc
    recommendations["recommended_h1"] = rec_h1
    recommendations["recommended_h2s"] = suggested_h2s
    recommendations["image_recommendations"] = imgs_recs
    recommendations["recommended_slug"] = suggested_slug
    recommendations["schema_notes"] = schema_notes
    return recommendations

def ai_rewrite(text, role, openai_key, max_tokens=120):
    """
    Simple wrapper to call OpenAI for rewriting meta/title/H1 text.
    role: 'title' / 'description' / 'h1'
    """
    if not openai:
        raise RuntimeError("OpenAI python package not available.")
    openai.api_key = openai_key
    prompt = ""
    if role == "title":
        prompt = f"Rewrite the following page title to be SEO-friendly (55-60 chars max), include the primary keyword if present. Title: '''{text}'''"
    elif role == "description":
        prompt = f"Rewrite the following meta description (140-160 chars), be concise and include the primary keyword if present. Description: '''{text}'''"
    elif role == "h1":
        prompt = f"Rewrite the following H1 heading to be clear and include the primary keyword where appropriate: '''{text}'''"
    else:
        prompt = f"Rewrite this text for SEO: '''{text}'''"
    # Using ChatCompletion (gpt-3.5/4 style)
    try:
        completion = openai.ChatCompletion.create(
            model="gpt-4o-mini", # change model as preferred
            messages=[{"role":"user","content":prompt}],
            max_tokens=max_tokens,
            temperature=0.3
        )
        return completion["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"ERROR_CALLING_OPENAI: {e}"

# -------------------------
# UI Layout
# -------------------------
with st.sidebar:
    st.header("Settings / Inputs")
    url_input = st.text_input("Enter Page URL", value="")
    rules_file = st.file_uploader("Upload consultant rules (JSON)", type=["json"])
    use_openai = st.checkbox("Enable OpenAI-powered rewrite (optional)", value=False)
    if use_openai:
        openai_key = st.text_input("OpenAI API Key", type="password")
    else:
        openai_key = None
    analyze_btn = st.button("Analyze URL")

st.info("Upload your consultant rules (.json). If you don't have it yet, use default behaviors (you can still analyze).")

if analyze_btn:
    if not url_input:
        st.error("Please provide a URL.")
    else:
        with st.spinner("Fetching page..."):
            try:
                html_text, final_url = fetch_page(url_input)
            except Exception as e:
                st.error(f"Failed to fetch URL: {e}")
                st.stop()
        # Extract
        with st.spinner("Extracting on-page elements..."):
            current = extract_meta_and_headings(html_text)
            schema = extract_schema(html_text, final_url)
            current["schema"] = schema
            current["fetched_url"] = final_url
        # Load rules
        if rules_file:
            try:
                rules = json.load(rules_file)
            except Exception as e:
                st.warning(f"Could not parse rules JSON. Using defaults. Error: {e}")
                rules = {}
        else:
            rules = {}
        # Set some defaults if not provided
        rules.setdefault("brand", "CRDMO")
        rules.setdefault("meta_title_max_chars", 60)
        rules.setdefault("meta_description_max_chars", 160)
        rules.setdefault("meta_title_position", "start")
        rules.setdefault("slug_max_words", 5)
        # Show current snapshot and schema
        st.subheader("Current Snapshot")
        col1, col2 = st.columns([2,1])
        with col1:
            st.markdown("**Meta title**")
            st.code(current.get("meta_title","(none)"))
            st.markdown("**Meta description**")
            st.code(current.get("meta_description","(none)"))
            st.markdown("**H1**")
            st.write(current.get("h1",[]))
            st.markdown("**H2** (first 10 shown)")
            st.write(current.get("h2",[])[:10])
            st.markdown("**H3** (first 10 shown)")
            st.write(current.get("h3",[])[:10])
            st.markdown("**Canonical / slug**")
            st.code(current.get("canonical") or final_url)
        with col2:
            st.markdown("**Images (src + alt)**")
            for img in current.get("images",[])[:20]:
                st.write(img)
            st.markdown("**Detected JSON-LD (schema) snippets**")
            st.write(current.get("schema",[])[:3])
        # Make rule-based suggestions
        with st.spinner("Generating recommendations..."):
            recs = make_rule_based_suggestions(current, rules, final_url)
        # If OpenAI enabled and key present, optionally rewrite
        if use_openai and openai_key:
            try:
                st.info("Generating AI rewrites (title/description/h1)...")
                recs["ai_meta_title"] = ai_rewrite(recs["recommended_meta_title"], "title", openai_key)
                recs["ai_meta_description"] = ai_rewrite(recs["recommended_meta_description"], "description", openai_key, max_tokens=200)
                recs["ai_h1"] = ai_rewrite(recs["recommended_h1"], "h1", openai_key)
            except Exception as e:
                st.warning(f"OpenAI rewrite failed: {e}")
        # Display side-by-side comparison (visual dashboard)
        st.subheader("Current vs Recommended")
        left, right = st.columns(2)
        with left:
            st.markdown("### Current")
            st.write("**Meta title**")
            st.write(current.get("meta_title","(none)"))
            st.write("**Meta description**")
            st.write(current.get("meta_description","(none)"))
            st.write("**H1**")
            st.write(current.get("h1",[]))
            st.write("**H2s**")
            st.write(current.get("h2",[])[:20])
            st.write("**Images (current alt)**")
            st.write([{"src":i["src"], "alt": i.get("alt","")} for i in current.get("images",[])])
            st.write("**URL (canonical)**")
            st.write(current.get("canonical") or final_url)
        with right:
            st.markdown("### Recommended (Rule-based)")
            st.write("**Meta title**")
            title_box = st.text_area("Suggested Meta Title (editable)", value=recs["recommended_meta_title"], key="title_edit")
            st.write("**Meta description**")
            desc_box = st.text_area("Suggested Meta Description (editable)", value=recs["recommended_meta_description"], key="desc_edit", height=120)
            st.write("**H1**")
            h1_box = st.text_input("Suggested H1 (editable)", value=recs["recommended_h1"], key="h1_edit")
            st.write("**H2s (recommendations)**")
            h2_box = st.text_area("Suggested H2s (line separated, editable)", value="\n".join(recs["recommended_h2s"]), key="h2_edit")
            st.write("**Images (suggested alt)**")
            # render image alt suggestions editable
            img_alt_updates = []
            for idx, img_r in enumerate(recs["image_recommendations"]):
                new_alt = st.text_input(f"Image {idx+1} alt (src: {img_r['src']})", value=img_r["suggested_alt"], key=f"img_{idx}")
                img_alt_updates.append({"src": img_r["src"], "current_alt": img_r["current_alt"], "suggested_alt": new_alt})
            st.write("**Suggested slug**")
            slug_box = st.text_input("Suggested URL slug", value=recs["recommended_slug"], key="slug_edit")
            st.write("**Schema notes**")
            for note in recs.get("schema_notes",[]):
                st.write("- " + note)
            # optionally show AI rewrites
            if use_openai and openai_key:
                st.markdown("**AI rewrites (optional)**")
                st.write("AI Title suggestion:")
                st.write(recs.get("ai_meta_title","(none)"))
                st.write("AI Description suggestion:")
                st.write(recs.get("ai_meta_description","(none)"))
                st.write("AI H1 suggestion:")
                st.write(recs.get("ai_h1","(none)"))
        # Let user accept or modify edits and then export
        st.subheader("Ready to export")
        export_name = st.text_input("Report filename (no extension)", value=f"seo_report_{datetime.date.today().isoformat()}")
        do_export = st.button("Generate Excel & Download")
        if do_export:
            # compile excel
            df_rows = []
            # meta row
            df_rows.append({
                "URL": final_url,
                "Element": "meta_title",
                "Current": current.get("meta_title",""),
                "Suggested": title_box,
                "Notes": ""
            })
            df_rows.append({
                "URL": final_url,
                "Element": "meta_description",
                "Current": current.get("meta_description",""),
                "Suggested": desc_box,
                "Notes": ""
            })
            df_rows.append({
                "URL": final_url,
                "Element": "h1",
                "Current": "|".join(current.get("h1",[])),
                "Suggested": h1_box,
                "Notes": ""
            })
            df_rows.append({
                "URL": final_url,
                "Element": "slug",
                "Current": current.get("canonical") or final_url,
                "Suggested": slug_box,
                "Notes": ""
            })
            # h2s
            df_rows.append({
                "URL": final_url,
                "Element": "h2s",
                "Current": "|".join(current.get("h2",[])),
                "Suggested": h2_box,
                "Notes": ""
            })
            # images
            for im in img_alt_updates:
                df_rows.append({
                    "URL": final_url,
                    "Element": f"image_alt_{im['src']}",
                    "Current": im.get("current_alt",""),
                    "Suggested": im.get("suggested_alt",""),
                    "Notes": ""
                })
            df = pd.DataFrame(df_rows)
            # Generate excel in memory
            towrite = BytesIO()
            with pd.ExcelWriter(towrite, engine="xlsxwriter") as writer:
                df.to_excel(writer, index=False, sheet_name="SEO_Updates")
                # also include raw json snapshots
                info_sheet = {
                    "page_url": final_url,
                    "fetched_date": datetime.datetime.utcnow().isoformat(),
                    "rules_used": json.dumps(rules)
                }
                info_df = pd.DataFrame([info_sheet])
                info_df.to_excel(writer, index=False, sheet_name="Metadata")
            towrite.seek(0)
            st.success("Excel generated. Click below to download.")
            st.download_button(label="Download Excel", data=towrite, file_name=f"{export_name}.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

