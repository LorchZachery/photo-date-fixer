"""SKILL.md frontmatter must load in strict YAML parsers (Codex, npx skills, Claude.ai, ChatGPT), not only Claude Code."""
import json
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SKILL_DIR = os.path.join(ROOT, "skills", "photo-date-fixer")
SKILL = os.path.join(SKILL_DIR, "SKILL.md")
FOOTER = ("<sub>Made by Lorch Labs LLC · [lorchlabs.com](https://lorchlabs.com) · "
          "[admin@lorchlabs.com](mailto:admin@lorchlabs.com)</sub>")


class Frontmatter(unittest.TestCase):
    def test_name_and_description_follow_the_agent_skills_spec(self):
        with open(SKILL, encoding="utf-8") as f:
            front = f.read().split("---")[1]
        self.assertRegex(front, r"(?m)^name: photo-date-fixer$")
        desc = re.search(r"(?m)^description: (.*)$", front).group(1)
        if desc[0] in "'\"":  # quoted scalar: strip the quotes
            self.assertEqual(desc[-1], desc[0])
            desc = desc[1:-1]
        else:  # plain scalar: these break strict YAML parsers
            self.assertNotIn(": ", desc)
            self.assertNotIn(" #", desc)
        self.assertLessEqual(len(desc), 1024)
        self.assertNotRegex(desc, "[<>]")  # OpenAI's skill validator rejects angle brackets


    def test_metadata(self):
        with open(SKILL, encoding="utf-8") as f:
            front = f.read().split("---")[1]
        self.assertRegex(front, r"(?m)^license: MIT$")
        self.assertRegex(front, r"(?m)^compatibility: ")
        self.assertRegex(front, r"(?m)^  author: Lorch Labs LLC$")
        self.assertRegex(front, r'(?m)^  version: "1.0.0"$')


class Links(unittest.TestCase):
    def test_every_script_and_reference_named_in_skill_md_exists(self):
        with open(SKILL, encoding="utf-8") as f:
            body = f.read()
        scripts = set(re.findall(r"\b([a-z_]+\.py)\b", body))
        refs = set(re.findall(r"references/[\w-]+\.md", body))
        self.assertGreaterEqual(len(refs), 3)
        for name in scripts:
            self.assertTrue(os.path.exists(os.path.join(SKILL_DIR, "scripts", name)), name)
        for rel in refs:
            self.assertTrue(os.path.exists(os.path.join(SKILL_DIR, rel)), rel)
        for f in os.listdir(os.path.join(SKILL_DIR, "scripts")):
            if f.endswith(".py") and f != "photokit.py":
                self.assertIn(f, scripts, f"{f} is not documented in SKILL.md")
        for f in os.listdir(os.path.join(SKILL_DIR, "references")):
            self.assertIn("references/" + f, refs, f"{f} is not listed in SKILL.md")


class RepoFiles(unittest.TestCase):
    def test_plugin_manifests(self):
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            plugin = json.load(f)
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json"), encoding="utf-8") as f:
            market = json.load(f)
        self.assertEqual(plugin["name"], "photo-date-fixer")
        self.assertEqual(plugin["version"], "1.0.0")
        self.assertEqual(plugin["repository"], "https://github.com/LorchZachery/photo-date-fixer")
        self.assertEqual(market["plugins"][0]["name"], "photo-date-fixer")
        self.assertIn("google takeout photos metadata fixer", plugin["keywords"])

    def test_readme_footer_and_license(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            readme = f.read()
        self.assertEqual(readme.rstrip("\n").split("\n")[-1], FOOTER)
        self.assertIn("/plugin marketplace add LorchZachery/photo-date-fixer", readme)
        self.assertIn("npx skills add LorchZachery/photo-date-fixer", readme)
        with open(os.path.join(ROOT, "LICENSE"), encoding="utf-8") as f:
            self.assertIn("Copyright (c) 2026 Lorch Labs LLC", f.read())


class Versions(unittest.TestCase):
    def test_version_is_the_same_everywhere(self):
        import sys
        sys.path.insert(0, os.path.join(SKILL_DIR, "scripts"))
        import photokit
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            v = json.load(f)["version"]
        with open(SKILL, encoding="utf-8") as f:
            self.assertIn(f'  version: "{v}"', f.read())
        self.assertEqual(photokit.VERSION, v)


if __name__ == "__main__":
    unittest.main()
