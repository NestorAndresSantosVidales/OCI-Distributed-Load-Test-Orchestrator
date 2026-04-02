#!/usr/bin/env python3
"""
har_to_jmx.py - Converts a HAR file to a JMeter-compatible JMX test plan.

Usage:
    python3 har_to_jmx.py <input.har> <output.jmx> [--users N] [--rampup S] [--duration S]
"""

import json
import sys
import argparse
from urllib.parse import urlparse, parse_qs
from xml.etree.ElementTree import Element, SubElement, tostring
from xml.dom import minidom


# ── Helpers ───────────────────────────────────────────────────────────────────

def prettify(elem):
    raw = tostring(elem, "unicode")
    return minidom.parseString(raw).toprettyxml(indent="  ")

def sp(name, value=""):
    el = Element("stringProp", attrib={"name": name})
    el.text = str(value) if value is not None else ""
    return el

def bp(name, value):
    el = Element("boolProp", attrib={"name": name})
    el.text = "true" if value else "false"
    return el

def ip(name, value):
    el = Element("intProp", attrib={"name": name})
    el.text = str(value)
    return el

STATIC_EXTS = (
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg",
    ".woff", ".woff2", ".ttf", ".eot", ".css", ".js",
    ".cur", ".html", ".htm", ".map", ".txt",
)

EXTERNAL_HOSTS = {
    "fonts.googleapis.com", "fonts.gstatic.com",
    "cdnjs.cloudflare.com", "code.jquery.com",
    "applepay.cdn-apple.com", "cdn.anglpay.gr4vy.app",
}

def is_static(url):
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in STATIC_EXTS)

def is_external(url, base_host):
    host = urlparse(url).netloc
    return host and (host != base_host or host in EXTERNAL_HOSTS)


# ── Result Collector helper ───────────────────────────────────────────────────

def make_result_collector(parent, gui_class, test_name, filename="", enabled=True):
    rc = SubElement(parent, "ResultCollector", attrib={
        "guiclass": gui_class,
        "testclass": "ResultCollector",
        "testname": test_name,
        "enabled": "true" if enabled else "false",
    })
    rc.append(bp("ResultCollector.error_logging", False))
    obj = SubElement(rc, "objProp")
    SubElement(obj, "name").text = "saveConfig"
    val = SubElement(obj, "value", attrib={"class": "SampleSaveConfiguration"})
    for tag, txt in [
        ("time","true"),("latency","true"),("timestamp","true"),("success","true"),
        ("label","true"),("code","true"),("message","true"),("threadName","true"),
        ("dataType","true"),("encoding","false"),("assertions","true"),
        ("subresults","true"),("responseData","false"),("samplerData","false"),
        ("xml","false"),("fieldNames","true"),("responseHeaders","false"),
        ("requestHeaders","false"),("responseDataOnError","false"),
        ("saveAssertionResultsFailureMessage","true"),("bytes","true"),
        ("sentBytes","true"),("url","true"),("threadCounts","true"),
        ("idleTime","true"),("connectTime","true"),
    ]:
        SubElement(val, tag).text = txt
    rc.append(sp("filename", filename))
    return rc


# ── Core builder ─────────────────────────────────────────────────────────────

def build_jmx(har_data, users=100, rampup=60, duration=300):
    entries = har_data["log"]["entries"]
    base_host = urlparse(entries[0]["request"]["url"]).netloc if entries else ""

    root = Element("jmeterTestPlan", attrib={
        "version": "1.2", "properties": "5.0", "jmeter": "5.6.3"
    })
    ht_root = SubElement(root, "hashTree")

    # ── Test Plan ─────────────────────────────────────────────────────────────
    tp = SubElement(ht_root, "TestPlan", attrib={
        "guiclass": "TestPlanGui", "testclass": "TestPlan",
        "testname": "Load Test Plan", "enabled": "true",
    })
    tp.append(sp("TestPlan.comments", f"Generated from HAR. Target: {base_host}"))
    tp.append(bp("TestPlan.functional_mode", False))
    tp.append(bp("TestPlan.serialize_threadgroups", False))
    tp.append(bp("TestPlan.tearDown_on_shutdown", True))
    tp.append(sp("TestPlan.user_define_classpath", ""))
    udv = SubElement(tp, "elementProp", attrib={
        "name": "TestPlan.user_defined_variables", "elementType": "Arguments",
        "guiclass": "ArgumentsPanel", "testclass": "Arguments",
        "testname": "User Defined Variables", "enabled": "true",
    })
    SubElement(udv, "collectionProp", attrib={"name": "Arguments.arguments"})

    ht_plan = SubElement(ht_root, "hashTree")

    # ── Cookie Manager ────────────────────────────────────────────────────────
    cm = SubElement(ht_plan, "CookieManager", attrib={
        "guiclass": "CookiePanel", "testclass": "CookieManager",
        "testname": "HTTP Cookie Manager", "enabled": "true",
    })
    SubElement(cm, "collectionProp", attrib={"name": "CookieManager.cookies"})
    cm.append(bp("CookieManager.clearEachIteration", False))
    cm.append(bp("CookieManager.controlledByThreadGroup", False))
    SubElement(ht_plan, "hashTree")

    # ── Cache Manager ─────────────────────────────────────────────────────────
    cache = SubElement(ht_plan, "CacheManager", attrib={
        "guiclass": "CacheManagerGui", "testclass": "CacheManager",
        "testname": "HTTP Cache Manager", "enabled": "true",
    })
    cache.append(bp("clearEachIteration", True))
    cache.append(bp("useExpires", True))
    SubElement(ht_plan, "hashTree")

    # ── HTTP Defaults ─────────────────────────────────────────────────────────
    defs = SubElement(ht_plan, "ConfigTestElement", attrib={
        "guiclass": "HttpDefaultsGui", "testclass": "ConfigTestElement",
        "testname": "HTTP Request Defaults", "enabled": "true",
    })
    defs.append(sp("HTTPSampler.domain", base_host))
    defs.append(sp("HTTPSampler.port", "443"))
    defs.append(sp("HTTPSampler.protocol", "https"))
    defs.append(sp("HTTPSampler.contentEncoding", "UTF-8"))
    defs.append(sp("HTTPSampler.path", ""))
    defs.append(sp("HTTPSampler.concurrentPool", "6"))
    defs.append(bp("HTTPSampler.image_parser", False))
    SubElement(ht_plan, "hashTree")

    # ── Thread Group ──────────────────────────────────────────────────────────
    tg = SubElement(ht_plan, "ThreadGroup", attrib={
        "guiclass": "ThreadGroupGui", "testclass": "ThreadGroup",
        "testname": f"Concurrent Users ({users})", "enabled": "true",
    })
    tg.append(sp("ThreadGroup.on_sample_error", "continue"))
    loop_ctrl = SubElement(tg, "elementProp", attrib={
        "name": "ThreadGroup.main_controller", "elementType": "LoopController",
        "guiclass": "LoopControlPanel", "testclass": "LoopController",
        "testname": "Loop Controller", "enabled": "true",
    })
    loop_ctrl.append(bp("LoopController.continue_forever", False))
    loop_ctrl.append(sp("LoopController.loops", "-1"))  # infinite, controlled by duration
    tg.append(sp("ThreadGroup.num_threads", str(users)))
    tg.append(sp("ThreadGroup.ramp_time", str(rampup)))
    tg.append(sp("ThreadGroup.duration", str(duration)))
    tg.append(sp("ThreadGroup.delay", "0"))
    tg.append(bp("ThreadGroup.scheduler", True))
    tg.append(bp("ThreadGroup.same_user_on_next_iteration", True))

    ht_tg = SubElement(ht_plan, "hashTree")

    # ── Samplers ──────────────────────────────────────────────────────────────
    sampler_count = 0
    skip_headers = {"host", "content-length", "connection",
                    ":method", ":path", ":scheme", ":authority"}

    for i, entry in enumerate(entries):
        req = entry["request"]
        url = req["url"]
        method = req["method"]
        parsed = urlparse(url)

        if is_static(url) or is_external(url, base_host):
            continue

        sampler_count += 1
        path = parsed.path
        query = parsed.query
        full_path = path + ("?" + query if query else "")

        sampler = SubElement(ht_tg, "HTTPSamplerProxy", attrib={
            "guiclass": "HttpTestSampleGui", "testclass": "HTTPSamplerProxy",
            "testname": f"#{sampler_count:02d} {method} {path[:55]}",
            "enabled": "true",
        })
        sampler.append(sp("HTTPSampler.domain", ""))
        sampler.append(sp("HTTPSampler.port", ""))
        sampler.append(sp("HTTPSampler.protocol", ""))
        sampler.append(sp("HTTPSampler.contentEncoding", "UTF-8"))
        sampler.append(sp("HTTPSampler.path", full_path))
        sampler.append(sp("HTTPSampler.method", method))
        sampler.append(bp("HTTPSampler.follow_redirects", True))
        sampler.append(bp("HTTPSampler.auto_redirects", False))
        sampler.append(bp("HTTPSampler.use_keepalive", True))
        sampler.append(bp("HTTPSampler.DO_MULTIPART_POST", False))

        # POST body
        post_data = req.get("postData", {}) or {}
        body_text = post_data.get("text", "")
        mime = post_data.get("mimeType", "")

        args_el = SubElement(sampler, "elementProp", attrib={
            "name": "HTTPsampler.Arguments", "elementType": "Arguments",
        })
        coll = SubElement(args_el, "collectionProp", attrib={"name": "Arguments.arguments"})

        if body_text and "application/x-www-form-urlencoded" in mime:
            sampler.append(bp("HTTPSampler.postBodyRaw", False))
            for pname, pvals in parse_qs(body_text, keep_blank_values=True).items():
                for pval in pvals:
                    arg = SubElement(coll, "elementProp", attrib={
                        "name": pname, "elementType": "HTTPArgument",
                    })
                    arg.append(bp("HTTPArgument.always_encode", True))
                    arg.append(sp("Argument.value", pval))
                    arg.append(sp("Argument.metadata", "="))
                    arg.append(bp("HTTPArgument.use_equals", True))
                    arg.append(sp("Argument.name", pname))
        elif body_text:
            sampler.append(bp("HTTPSampler.postBodyRaw", True))
            arg = SubElement(coll, "elementProp", attrib={"name": "", "elementType": "HTTPArgument"})
            arg.append(bp("HTTPArgument.always_encode", False))
            arg.append(sp("Argument.value", body_text))
            arg.append(sp("Argument.metadata", "="))
        else:
            sampler.append(bp("HTTPSampler.postBodyRaw", False))

        # Per-sampler hash tree with headers
        ht_sampler = SubElement(ht_tg, "hashTree")
        hm = SubElement(ht_sampler, "HeaderManager", attrib={
            "guiclass": "HeaderPanel", "testclass": "HeaderManager",
            "testname": f"Headers #{sampler_count:02d}", "enabled": "true",
        })
        hdr_coll = SubElement(hm, "collectionProp", attrib={"name": "HeaderManager.headers"})
        for h in req.get("headers", []):
            if h["name"].lower() in skip_headers:
                continue
            hel = SubElement(hdr_coll, "elementProp", attrib={"name": "", "elementType": "Header"})
            hel.append(sp("Header.name", h["name"]))
            hel.append(sp("Header.value", h["value"]))
        SubElement(ht_sampler, "hashTree")

        # Think time between requests (capped 500ms–3000ms)
        if i > 0:
            think_ms = min(max(int(entries[i - 1].get("time", 0)), 500), 3000)
            if think_ms >= 500:
                timer = SubElement(ht_sampler, "UniformRandomTimer", attrib={
                    "guiclass": "UniformRandomTimerGui",
                    "testclass": "UniformRandomTimer",
                    "testname": "Think Time",
                    "enabled": "true",
                })
                timer.append(sp("RandomTimer.range", str(think_ms // 2)))
                timer.append(sp("ConstantTimer.delay", str(think_ms // 2)))
                SubElement(ht_sampler, "hashTree")

    # ── Response Assertion ────────────────────────────────────────────────────
    ra = SubElement(ht_tg, "ResponseAssertion", attrib={
        "guiclass": "AssertionGui", "testclass": "ResponseAssertion",
        "testname": "Assert HTTP 200", "enabled": "true",
    })
    ra_coll = SubElement(ra, "collectionProp", attrib={"name": "Asserion.test_strings"})
    SubElement(ra_coll, "stringProp", attrib={"name": "49586"}).text = "200"
    ra.append(sp("Assertion.custom_message", "Expected HTTP 200"))
    ra.append(sp("Assertion.test_field", "Assertion.response_code"))
    ra.append(bp("Assertion.assume_success", False))
    ra.append(ip("Assertion.test_type", 8))
    SubElement(ht_tg, "hashTree")

    # ── Listeners ─────────────────────────────────────────────────────────────
    make_result_collector(ht_tg, "StatVisualizer", "Aggregate Report", "results.jtl", True)
    SubElement(ht_tg, "hashTree")
    make_result_collector(ht_tg, "ViewResultsFullVisualizer", "View Results Tree", "", False)
    SubElement(ht_tg, "hashTree")

    print(f"[OK] {sampler_count} samplers | base host: {base_host} | users: {users} | rampup: {rampup}s | duration: {duration}s")
    return root


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Convert HAR to JMeter JMX")
    parser.add_argument("har",      help="Input HAR file")
    parser.add_argument("jmx",      help="Output JMX file")
    parser.add_argument("--users",    type=int, default=100)
    parser.add_argument("--rampup",   type=int, default=60)
    parser.add_argument("--duration", type=int, default=300)
    args = parser.parse_args()

    with open(args.har, "r", encoding="utf-8") as f:
        har_data = json.load(f)

    root = build_jmx(har_data, users=args.users, rampup=args.rampup, duration=args.duration)
    xml_str = prettify(root)

    with open(args.jmx, "w", encoding="utf-8") as f:
        f.write(xml_str)

    print(f"[OK] JMX saved: {args.jmx}")


if __name__ == "__main__":
    main()
