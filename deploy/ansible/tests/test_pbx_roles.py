"""Offline PBX role contracts; never load a live inventory or contact a PBX."""

import configparser
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

from ansible.parsing.dataloader import DataLoader
from ansible.plugins.filter.core import regex_escape
from ansible.plugins.test.core import search
from ansible.template import Templar
try:
    from ansible.template import trust_as_template
except ImportError:  # pragma: no cover - older ansible-core without data tagging
    def trust_as_template(value):
        return value
from jinja2 import Environment, FileSystemLoader, StrictUndefined
import yaml


ANSIBLE = Path(__file__).resolve().parents[1]
ROLE = ANSIBLE / "roles" / "asterisk_py_phone_caller"
LEGACY = ANSIBLE / "asterisk_py-phone-caller"


def load_yaml(path):
    return yaml.safe_load(path.read_text())


def tasks(filename):
    return load_yaml(ROLE / "tasks" / filename)


def walk_tasks(items):
    for task in items:
        yield task
        for key in ("block", "rescue", "always"):
            yield from walk_tasks(task.get(key, []))


class PbxCompatibilityTests(unittest.TestCase):
    def test_wrapper_preserves_hosts_and_selects_only_pbx(self):
        plays = load_yaml(LEGACY / "deploy_asterisk.yml")
        self.assertEqual(len(plays), 1)
        self.assertEqual(plays[0]["ansible.builtin.import_playbook"], "../site.yml")
        variables = plays[0]["vars"]
        self.assertEqual(variables["stack_hosts"], "pbx_servers:all")
        self.assertIs(variables["stack_deploy_asterisk"], True)
        self.assertIs(variables["stack_deploy_python"], False)
        self.assertIs(variables["stack_deploy_openalert"], False)
        self.assertIs(variables["stack_legacy_platform"], True)
        self.assertNotIn("vars_files", plays[0])
        self.assertNotIn("roles", plays[0])
        self.assertNotIn("python_config", str(plays))

    def test_legacy_vault_mapping_and_local_extensions_are_preserved(self):
        variables = load_yaml(LEGACY / "deploy_asterisk.yml")[0]["vars"]
        expected = {
            "ari_password": "{{ vault_ari_password | default('change_me') }}",
            "sip_username": "{{ vault_sip_username | default('py-phone-caller') }}",
            "sip_password": "{{ vault_sip_password | default('py-phone-caller') }}",
            "local_sip": True,
            "local_sip_exten": 2500,
            "local_sip_pass": "{{ vault_local_sip_pass | default('change_me') }}",
            "local_iax": True,
            "local_iax_exten": 2600,
            "local_iax_pass": "{{ vault_local_iax_pass | default('change_me') }}",
        }
        for key, value in expected.items():
            self.assertEqual(variables[key], value)

    def test_config_uses_shared_roles_without_an_implicit_inventory(self):
        config = configparser.ConfigParser()
        config.read(LEGACY / "ansible.cfg")
        self.assertEqual(config["defaults"]["roles_path"], "../roles")
        self.assertNotIn("inventory", config["defaults"])
        self.assertIn("../.collections", config["defaults"]["collections_path"])
        self.assertTrue(config["defaults"].getboolean("host_key_checking"))
        self.assertEqual(config["defaults"]["vars_plugins_enabled"], "host_group_vars,pbx_legacy_vars")

    def test_legacy_requirements_match_root_pins(self):
        requirements = load_yaml(LEGACY / "requirements.yml")
        self.assertEqual(requirements, load_yaml(ANSIBLE / "requirements.yml"))
        for collection in requirements["collections"]:
            self.assertRegex(collection["version"], r"^\d+\.\d+\.\d+$")


class PbxRoleTests(unittest.TestCase):
    def setUp(self):
        self.defaults = load_yaml(ROLE / "defaults" / "main.yml")
        self.environment = Environment(
            loader=FileSystemLoader(ROLE / "templates"), undefined=StrictUndefined
        )

    def test_templates_render_using_only_pbx_defaults(self):
        for local in (False, True):
            variables = self.defaults | {"local_sip": local, "local_iax": local}
            for name in self.environment.list_templates():
                with self.subTest(local=local, template=name):
                    self.assertTrue(self.environment.get_template(name).render(variables).strip() or name == "iax.conf.j2")

    def test_configured_context_flows_to_local_endpoints_and_dialplan(self):
        variables = self.defaults | {
            "asterisk_context": "isolated-pbx",
            "asterisk_extension": "4567",
            "ari_app_name": "isolated-ari",
            "callback_service_url": "http://127.0.0.1:9999",
            "local_sip": True,
            "local_iax": True,
        }
        for name in ("pjsip.conf.j2", "iax.conf.j2"):
            rendered = self.environment.get_template(name).render(variables)
            self.assertIn("context=isolated-pbx", rendered)
            self.assertNotIn("context=py-phone-caller", rendered)
        dialplan = self.environment.get_template("extensions.conf.j2").render(variables)
        self.assertIn("[isolated-pbx]", dialplan)
        self.assertIn("exten => 4567,1", dialplan)
        self.assertIn("Stasis(isolated-ari)", dialplan)
        self.assertIn("http://127.0.0.1:9999/heard", dialplan)
        self.assertIn("http://127.0.0.1:9999/ack", dialplan)

    def test_role_has_no_python_or_other_role_dependencies(self):
        self.assertEqual(load_yaml(ROLE / "meta" / "main.yml")["dependencies"], [])
        for path in (ROLE / "tasks").iterdir():
            text = path.read_text()
            self.assertNotIn("settings.toml", text)
            self.assertNotIn("python_config", text)
            self.assertNotIn("vars_files", text)

    def test_disabled_trunk_has_no_registration_or_external_peer(self):
        rendered = self.environment.get_template("pjsip.conf.j2").render(
            self.defaults | {"asterisk_sip_trunk_enabled": False, "local_sip": True}
        )
        self.assertNotIn("type=registration", rendered)
        self.assertNotIn(self.defaults["sip_provider_host"], rendered)
        self.assertIn("type=endpoint", rendered)
        self.assertIn("context=py-phone-caller", rendered)

    def test_partial_includes_remain_non_destructive(self):
        include = next(t for t in tasks("configure.yml") if t.get("ansible.builtin.lineinfile", {}).get("line", "").startswith("#include"))
        expected = {"extensions.conf", "pjsip.conf", "ari.conf", "iax.conf"}
        self.assertEqual({item["file"] for item in include["loop"]}, expected)
        self.assertIs(include["diff"], False)
        self.assertIs(include["no_log"], True)
        template = next(t for t in tasks("configure.yml") if "ansible.builtin.template" in t)
        self.assertEqual({item["dest"] for item in template["loop"]}, {name.replace(".conf", "_py_phone_caller.conf") for name in expected})

    def test_credentials_are_never_logged_or_diffed(self):
        for task in tasks("configure.yml"):
            if "ansible.builtin.template" in task or "community.general.ini_file" in task or task.get("ansible.builtin.lineinfile", {}).get("line", "").startswith("#include"):
                with self.subTest(task=task["name"]):
                    self.assertIs(task.get("no_log"), True)
                    self.assertIs(task.get("diff"), False)
            if "community.general.ini_file" in task:
                self.assertEqual(task["community.general.ini_file"]["mode"], "0640")
                self.assertIs(task["community.general.ini_file"]["backup"], False)

    def test_sounds_pin_is_validated_before_mutation(self):
        main = tasks("main.yml")
        includes = [t["ansible.builtin.include_tasks"] for t in main if "ansible.builtin.include_tasks" in t]
        self.assertEqual(includes[0], "preflight.yml")
        preflight = tasks("preflight.yml")
        assertions = [t for t in preflight if "ansible.builtin.assert" in t]
        pin = next(t for t in assertions if "asterisk_core_sounds_sha256" in str(t))
        self.assertIn("asterisk_core_sounds_version", str(pin))
        self.assertIn("[0-9a-fA-F]{64}", str(pin))
        self.assertIn("not standard_sounds_check.stat.exists", str(pin))
        self.assertEqual(self.defaults["asterisk_core_sounds_sha256"], "")
        for task in preflight:
            self.assertTrue(any(module in task for module in ("ansible.builtin.assert", "ansible.builtin.stat")))

    def test_remote_downloads_are_versioned_https_and_verified(self):
        downloads = []
        for path in (ROLE / "tasks").iterdir():
            for task in walk_tasks(load_yaml(path)):
                if "ansible.builtin.get_url" in task:
                    downloads.append(task["ansible.builtin.get_url"])
                if "ansible.builtin.unarchive" in task:
                    self.assertNotIn("://", task["ansible.builtin.unarchive"]["src"])
                    self.assertNotIn("ignore_errors", task)
        self.assertTrue(downloads)
        for download in downloads:
            self.assertTrue(download["url"].startswith("https://"))
            self.assertNotIn("current", download["url"])
            if download["url"] == "https://repo.allstarlink.org/public/allstarlink.asc":
                self.assertEqual(download["checksum"], "sha256:88bd5cb1f27cd1ccc3fc60e85f636bb072b2351c33437822f9b0a9edc737d7e7")
            else:
                self.assertIn("asterisk_core_sounds_version", download["url"])
                self.assertEqual(download["checksum"], "sha256:{{ asterisk_core_sounds_sha256 }}")

    def test_allstarlink_uses_exact_packages_scoped_key_and_no_autostart(self):
        provider = tasks("install_allstarlink.yml")
        install = next(t["ansible.builtin.apt"] for t in provider if "name" in t.get("ansible.builtin.apt", {}))
        self.assertEqual(install["policy_rc_d"], 101)
        self.assertFalse(install["install_recommends"])
        self.assertFalse(install["allow_unauthenticated"])
        self.assertFalse(install["allow_downgrade"])
        self.assertTrue(install["fail_on_autoremove"])
        self.assertEqual(install["name"], [
            "asl3-asterisk={{ asterisk_allstarlink_version }}",
            "asl3-asterisk-modules={{ asterisk_allstarlink_version }}",
            "asl3-asterisk-config={{ asterisk_allstarlink_version }}",
            "asterisk-core-sounds-en-wav",
        ])
        source = next(t["ansible.builtin.copy"]["content"] for t in provider if t.get("ansible.builtin.copy", {}).get("dest", "").endswith(".sources"))
        self.assertIn("Signed-By: /etc/apt/keyrings/py-phone-caller-allstarlink.asc", source)
        self.assertIn("Components: main\n", source)
        self.assertIn("ansible_facts['architecture']", source)
        self.assertNotIn("trusted=yes", source)
        pin = next(t["ansible.builtin.copy"]["content"] for t in provider if "/preferences.d/" in t.get("ansible.builtin.copy", {}).get("dest", ""))
        self.assertIn("Package: *\nPin: origin repo.allstarlink.org\nPin-Priority: -1", pin)

    def test_allstarlink_module_list_excludes_radio_and_optional_network_transports(self):
        rendered = self.environment.get_template("modules_allstarlink.conf.j2").render(
            self.defaults | {"asterisk_sip_trunk_enabled": False, "local_iax": False}
        )
        self.assertIn("autoload=no", rendered)
        self.assertIn("load=res_websocket_client.so", rendered)
        for module in ("app_rpt", "chan_simpleusb", "res_usbradio", "res_rpt", "chan_echolink", "chan_iax2", "res_pjsip_outbound_registration"):
            self.assertNotIn(module, rendered)
        for module in ("chan_pjsip", "app_stasis", "res_ari_asterisk"):
            self.assertIn(f"require={module}.so", rendered)

    def test_provider_conflicts_are_checked_before_any_debian_install(self):
        first = tasks("install_Debian.yml")[0]
        self.assertEqual(first["ansible.builtin.include_tasks"], "provider_guard.yml")
        for task in tasks("provider_guard.yml"):
            self.assertTrue(any(module in task for module in (
                "ansible.builtin.assert", "ansible.builtin.stat", "ansible.builtin.slurp", "ansible.builtin.package_facts"
            )))
        guard = str(tasks("provider_guard.yml"))
        self.assertIn("'asterisk' not in ansible_facts.packages", guard)
        self.assertIn("'asl3-asterisk' not in ansible_facts.packages", guard)
        self.assertIn("/etc/asterisk", guard)
        self.assertIn("/usr/local/sbin/asterisk", guard)

    def test_allstarlink_module_configuration_has_only_one_writer(self):
        change = next(t for t in tasks("configure.yml") if t.get("ansible.builtin.lineinfile", {}).get("line") == "noload => chan_sip.so")
        self.assertIn("asterisk_package_provider == 'distro'", change["when"])

    def test_iax_is_explicit_private_and_requires_its_module(self):
        self.assertFalse(self.defaults["local_iax"])
        self.assertEqual(self.defaults["asterisk_iax_bindaddr"], "127.0.0.1")
        self.assertEqual(self.defaults["asterisk_iax_bindport"], 4569)
        variables = self.defaults | {
            "local_iax": True, "local_iax_exten": 2600,
            "local_iax_pass": "SYNTHETIC_IAX_SECRET_1234",
        }
        rendered = self.environment.get_template("iax.conf.j2").render(variables)
        self.assertIn("[2600]", rendered)
        self.assertIn("secret=SYNTHETIC_IAX_SECRET_1234", rendered)
        self.assertIn("requirecalltoken=yes", rendered)
        self.assertNotIn("register", rendered)
        modules = self.environment.get_template("modules_allstarlink.conf.j2").render(variables)
        self.assertIn("require=chan_iax2.so", modules)
        self.assertNotIn("secret=", self.environment.get_template("iax.conf.j2").render(self.defaults))

    def test_distro_checks_candidates_before_apt_and_suppresses_autostart(self):
        install = tasks("install_Debian.yml")
        check = next(i for i, task in enumerate(install)
                     if task.get("ansible.builtin.include_tasks") == "distro_package_check.yml")
        apt = next(i for i, task in enumerate(install) if "ansible.builtin.apt" in task)
        self.assertLess(check, apt)
        self.assertEqual(install[apt]["ansible.builtin.apt"]["policy_rc_d"], 101)
        probe = tasks("distro_package_check.yml")[0]
        self.assertEqual(probe["ansible.builtin.command"]["argv"], ["apt-cache", "policy", "{{ item }}"])
        self.assertFalse(probe["changed_when"])

    def test_iax_verification_is_read_only_and_secret_safe(self):
        verification = tasks("verify_iax.yml")
        self.assertIn("iax2 show peer", str(verification))
        self.assertIn("chan_iax2", str(verification))
        self.assertIn("asterisk_iax_bindaddr", str(verification))
        for task in verification:
            if "ansible.builtin.command" in task:
                self.assertFalse(task["changed_when"])
                self.assertNotIn("originate", str(task["ansible.builtin.command"]))
            if "peer" in task.get("name", "").lower():
                self.assertTrue(task["no_log"])

    def test_check_mode_never_forces_host_mutations(self):
        for path in (ROLE / "tasks").iterdir():
            for task in walk_tasks(load_yaml(path)):
                if task.get("check_mode") is False:
                    self.assertIn("ansible.builtin.command", task, task["name"])
                    self.assertIs(task["changed_when"], False)
                    self.assertEqual(task["ansible.builtin.command"]["argv"][:2], ["apt-cache", "policy"])

    def test_handlers_are_change_driven_and_failures_are_visible(self):
        for task in tasks("main.yml"):
            self.assertNotIn("notify", task)
        for handler in load_yaml(ROLE / "handlers" / "main.yml"):
            self.assertNotIn("ignore_errors", handler)
        for task in tasks("configure.yml"):
            if "community.general.seport" in task:
                self.assertNotIn("notify", task)

    def test_exten_1000_template_and_verify_contracts(self):
        self.assertFalse(self.defaults["asterisk_sip_exten_1000_enabled"])
        self.assertEqual(self.defaults["asterisk_sip_exten_1000"], "1000")
        self.assertEqual(self.defaults["asterisk_sip_exten_1000_password_length"], 24)
        self.assertTrue(self.defaults["asterisk_sip_exten_1000_log_password"])
        self.assertFalse(self.defaults["asterisk_sip_exten_1000_rotate_password"])
        self.assertEqual(self.defaults["asterisk_sip_exten_1000_qualify_frequency"], 0)

        variables = self.defaults | {
            "asterisk_sip_trunk_enabled": False,
            "asterisk_sip_exten_1000_enabled": True,
            "_asterisk_sip_exten_1000_password": "AbCdEfGh12345678IjKlMnOp",
        }
        pjsip = self.environment.get_template("pjsip.conf.j2").render(variables)
        self.assertIn("[1000]", pjsip)
        self.assertIn("context=py-phone-caller", pjsip)
        self.assertIn("allow=ulaw,alaw,gsm,g722", pjsip)
        self.assertIn("force_rport=yes", pjsip)
        self.assertIn("dtmf_mode=auto", pjsip)
        self.assertIn("password=AbCdEfGh12345678IjKlMnOp", pjsip)
        self.assertIn("username=1000", pjsip)
        self.assertIn("max_contacts=1", pjsip)
        self.assertIn("remove_existing=yes", pjsip)
        self.assertIn("qualify_frequency=0", pjsip)

        dialplan = self.environment.get_template("extensions.conf.j2").render(variables)
        self.assertIn("exten => 1000,1", dialplan)
        self.assertIn("Dial(PJSIP/1000,30)", dialplan)
        self.assertIn("exten => _XXXX,1", dialplan)

        verification = tasks("verify_local_sip_exten_1000.yml")
        self.assertIn("pjsip show endpoint", str(verification))
        for task in verification:
            if "ansible.builtin.command" in task:
                self.assertFalse(task["changed_when"])
                self.assertTrue(task["no_log"])
                self.assertNotIn("originate", str(task["ansible.builtin.command"]))
            if "ansible.builtin.assert" in task:
                self.assertTrue(task["no_log"])

    def test_dual_mode_call_flow_defaults_sounds_and_dialplan(self):
        self.assertEqual(self.defaults["asterisk_call_flow_mode"], "basic")
        self.assertEqual(self.defaults["asterisk_call_flow_max_repeats"], 3)

        expected_sounds = [
            "greeting-message.wav",
            "press-4-for-acknowledgement.wav",
            "acknowledgement-extended.wav",
            "no-other-oncall-contact.wav",
            "escalating-to-next-contact.wav",
        ]
        for filename in expected_sounds:
            self.assertIn(filename, self.defaults["custom_audio_files"])
            sound_path = ROLE / "files" / "sounds" / filename
            self.assertTrue(sound_path.is_file(), f"Missing sound file: {sound_path}")
            self.assertGreater(sound_path.stat().st_size, 0)

        dialplan = self.environment.get_template("extensions.conf.j2").render(self.defaults)
        for token in (
            "PPC_CALL_FLOW",
            "PPC_MAX_REPEATS",
            "Playback(greeting-message)",
            "same => n(play_alert),Stasis(py-phone-caller)",
            "Read(get,press-4-for-acknowledgement&beep,1,,,5)",
            "NoOp(Py-Phone-Caller Basic DTMF=${get} READSTATUS=${READSTATUS})",
            "Read(get,acknowledgement-extended&beep,1,,,5)",
            "NoOp(Py-Phone-Caller Advanced DTMF=${get} READSTATUS=${READSTATUS})",
            "no-other-oncall-contact",
            "escalating-to-next-contact",
            "/escalate?asterisk_chan=${CHANNEL(uniqueid)}&format=text",
            "NoOp(Py-Phone-Caller ESCALATE_RES=${ESC_RES})",
            "/ack?asterisk_chan=${CHANNEL(uniqueid)}",
            "NoOp(Py-Phone-Caller ACK_RES=${RES})",
            "play_alert",
            "basic_menu",
            "adv_menu",
        ):
            self.assertIn(token, dialplan)
        for forbidden in (
            'Read(get,"silence/1",1,,,5)',
            "Playback(press-4-for-acknowledgement)",
            "Playback(acknowledgement-extended)",
            "Playback(beep)",
        ):
            self.assertNotIn(forbidden, dialplan)
        # Greeting and Stasis alert playback must remain uninterruptible ahead of DTMF menus.
        self.assertLess(
            dialplan.index("Playback(greeting-message)"),
            dialplan.index("same => n(play_alert),Stasis(py-phone-caller)"),
        )
        self.assertLess(
            dialplan.index("same => n(play_alert),Stasis(py-phone-caller)"),
            dialplan.index("Read(get,press-4-for-acknowledgement&beep,1,,,5)"),
        )

    def test_multilanguage_dialplan_defaults_sounds_and_template(self):
        expected_langs = [
            "en", "es", "it", "fr", "de", "ru", "zh", "hi", "he", "ar", "pt_PT", "pt_BR",
        ]
        expected_prompts = [
            "greeting-message.wav",
            "press-4-for-acknowledgement.wav",
            "acknowledgement-extended.wav",
            "no-other-oncall-contact.wav",
            "escalating-to-next-contact.wav",
            "goodbye-message.wav",
        ]
        self.assertEqual(self.defaults["asterisk_dialplan_language"], "en")
        self.assertEqual(self.defaults["asterisk_dialplan_languages"], expected_langs)
        self.assertEqual(len(expected_langs) * len(expected_prompts), 72)
        self.assertIs(self.defaults["asterisk_install_core_sound_languages"], True)
        self.assertEqual(self.defaults["asterisk_sounds_base_dir"], "/usr/share/asterisk/sounds")
        self.assertEqual(self.defaults["custom_audio_files"], expected_prompts)

        bundled_count = 0
        for lang in expected_langs:
            for filename in expected_prompts:
                sound_path = ROLE / "files" / "sounds" / lang / filename
                with self.subTest(lang=lang, filename=filename):
                    self.assertTrue(sound_path.is_file(), f"Missing localized sound: {sound_path}")
                    self.assertGreater(sound_path.stat().st_size, 44)
                    bundled_count += 1
        self.assertEqual(bundled_count, 72)

        for default_lang in ("en", "es", "pt_PT", "pt_BR"):
            dialplan = self.environment.get_template("extensions.conf.j2").render(
                self.defaults | {"asterisk_dialplan_language": default_lang}
            )
            self.assertIn(
                f'Set(DIALPLAN_LANG=${{IF($["${{PPC_DIALPLAN_LANG}}"!=""]?${{PPC_DIALPLAN_LANG}}:{default_lang})}})',
                dialplan,
            )
            self.assertIn("Set(CHANNEL(language)=${DIALPLAN_LANG})", dialplan)
            self.assertLess(
                dialplan.index("Set(CHANNEL(language)=${DIALPLAN_LANG})"),
                dialplan.index("Playback(greeting-message)"),
            )
            # Asterisk fileexists_core() (main/file.c) natively searches
            # <lang> -> <lang without dialect> -> root -> en (DEFAULT_LANGUAGE),
            # so beep falls back to English without temporary
            # CHANNEL(language) switches or root symlinks.
            self.assertNotIn("Set(CHANNEL(language)=en)", dialplan)
            self.assertEqual(dialplan.count("Set(CHANNEL(language)=${DIALPLAN_LANG})"), 1)
            self.assertEqual(dialplan.count("Playback(goodbye-message)"), 3)
            self.assertNotIn("vm-goodbye", dialplan)

        configure_tasks = tasks("configure.yml")
        base_dir_task = next(
            t for t in configure_tasks if t["name"] == "Ensure Asterisk base sounds directory exists"
        )
        self.assertEqual(base_dir_task["ansible.builtin.file"], {
            "path": "{{ asterisk_sounds_base_dir }}",
            "state": "directory",
        })
        self.assertEqual(base_dir_task["when"], "asterisk_sounds_base_dir != asterisk_sounds_dir")

        compat_dir_task = next(
            t for t in configure_tasks if t["name"] == "Create custom sounds directory"
        )
        self.assertEqual(compat_dir_task["ansible.builtin.file"]["path"], "{{ asterisk_sounds_dir }}")
        self.assertEqual(compat_dir_task["ansible.builtin.file"]["owner"], "{{ asterisk_user }}")
        self.assertEqual(compat_dir_task["ansible.builtin.file"]["group"], "{{ asterisk_group }}")
        self.assertEqual(compat_dir_task["ansible.builtin.file"]["mode"], "0755")

        lang_dirs_task = next(
            t for t in configure_tasks
            if t["name"] == "Create localized custom sounds directories for enabled dialplan languages"
        )
        self.assertEqual(lang_dirs_task["ansible.builtin.file"]["path"], "{{ asterisk_sounds_base_dir }}/{{ item }}")
        self.assertEqual(lang_dirs_task["ansible.builtin.file"]["owner"], "{{ asterisk_user }}")
        self.assertEqual(lang_dirs_task["ansible.builtin.file"]["group"], "{{ asterisk_group }}")
        self.assertEqual(lang_dirs_task["ansible.builtin.file"]["mode"], "0755")

        root_copy_task = next(
            t for t in configure_tasks
            if t["name"] == "Deploy default-language fallback custom .wav files to sounds root"
        )
        self.assertEqual(root_copy_task["ansible.builtin.copy"]["dest"], "{{ asterisk_sounds_base_dir }}/{{ item }}")
        self.assertIn("omit", root_copy_task["ansible.builtin.copy"]["owner"])
        self.assertIn("omit", root_copy_task["ansible.builtin.copy"]["group"])
        self.assertEqual(root_copy_task["ansible.builtin.copy"]["mode"], "0644")
        self.assertFalse(
            any(
                isinstance(t.get("ansible.builtin.file"), dict)
                and t["ansible.builtin.file"].get("state") == "link"
                for t in walk_tasks(configure_tasks)
            ),
            "configure.yml must not create unowned symlinks in package-managed sounds root",
        )

    def test_os_core_sound_language_pack_tasks_are_nonfatal_and_airgap_safe(self):
        debian_vars = load_yaml(ROLE / "vars" / "Debian.yml")
        redhat_vars = load_yaml(ROLE / "vars" / "RedHat.yml")
        for lang in ("es", "fr", "it", "ru"):
            self.assertIn(lang, debian_vars["asterisk_core_sound_language_packages"])
            self.assertIn(lang, redhat_vars["asterisk_core_sound_language_packages"])
        for lang in ("pt_PT", "pt_BR"):
            self.assertNotIn(lang, debian_vars["asterisk_core_sound_language_packages"])
            self.assertNotIn(lang, redhat_vars["asterisk_core_sound_language_packages"])

        debian_tasks = tasks("install_Debian.yml")
        debian_optional = debian_tasks[4:]
        self.assertEqual(len(debian_optional), 4)
        for task in debian_optional:
            self.assertIn("asterisk_package_provider == 'distro'", task["when"], task["name"])
            self.assertIn("py_phone_caller_connectivity | default('online') != 'airgapped'", task["when"], task["name"])
        debian_probe = next(
            t for t in debian_optional
            if "ansible.builtin.command" in t and "core sound language" in t["name"].lower()
        )
        self.assertEqual(debian_probe["ansible.builtin.command"]["argv"][:2], ["apt-cache", "policy"])
        self.assertIs(debian_probe["changed_when"], False)
        self.assertIs(debian_probe["failed_when"], False)

        debian_block = next(t for t in debian_optional if "block" in t and "core sound" in t["name"].lower())
        self.assertIn("rescue", debian_block)
        self.assertIn("asterisk_install_core_sound_languages", str(debian_block["when"]))
        debian_apt = debian_block["block"][0]
        self.assertIs(debian_apt["ansible.builtin.apt"]["update_cache"], False)
        self.assertEqual(debian_apt["ansible.builtin.apt"]["policy_rc_d"], 101)
        self.assertLessEqual(debian_apt["timeout"], 120)

        redhat_tasks = tasks("install_RedHat.yml")
        redhat_optional = redhat_tasks[7:]
        self.assertEqual(len(redhat_optional), 4)
        for task in redhat_optional:
            self.assertIn("asterisk_package_provider == 'distro'", task["when"], task["name"])
            self.assertIn("py_phone_caller_connectivity | default('online') != 'airgapped'", task["when"], task["name"])
        redhat_probe = next(
            t for t in redhat_optional
            if "ansible.builtin.command" in t and "core sound language" in t["name"].lower()
        )
        self.assertEqual(redhat_probe["ansible.builtin.command"]["argv"][:3], ["dnf", "-C", "repoquery"])
        self.assertIs(redhat_probe["changed_when"], False)
        self.assertIs(redhat_probe["failed_when"], False)

        redhat_block = next(t for t in redhat_optional if "block" in t and "core sound" in t["name"].lower())
        self.assertIn("rescue", redhat_block)
        redhat_dnf = redhat_block["block"][0]
        self.assertIs(redhat_dnf["ansible.builtin.dnf"]["update_cache"], False)
        self.assertLessEqual(redhat_dnf["timeout"], 120)

        debian_select = next(
            t for t in debian_optional
            if t["name"] == "Select installable Debian core sound language packages"
        )
        debian_expr = debian_select["ansible.builtin.set_fact"]["_asterisk_available_sound_packages"]
        debian_templar = Templar(
            loader=DataLoader(),
            variables={
                "_asterisk_debian_sound_candidates": {
                    "results": [
                        {
                            "item": "asterisk-core-sounds-es",
                            "rc": 0,
                            "stdout": (
                                "asterisk-core-sounds-es:\n"
                                "  Installed: (none)\n"
                                "  Candidate: 1.6.1-1build1\n"
                                "  Version table:\n"
                            ),
                        },
                        {
                            "item": "asterisk-core-sounds-xx",
                            "rc": 0,
                            "stdout": (
                                "asterisk-core-sounds-xx:\n"
                                "  Installed: (none)\n"
                                "  Candidate: (none)\n"
                            ),
                        },
                        {
                            "item": "asterisk-core-sounds-err",
                            "rc": 100,
                            "stdout": "N: Unable to locate package\n",
                        },
                    ]
                }
            },
        )
        self.assertEqual(
            debian_templar.template(trust_as_template(debian_expr)),
            ["asterisk-core-sounds-es"],
        )

        redhat_select = next(
            t for t in redhat_optional
            if t["name"] == "Select installable RedHat core sound language packages"
        )
        redhat_expr = redhat_select["ansible.builtin.set_fact"]["_asterisk_available_sound_packages"]
        redhat_templar = Templar(
            loader=DataLoader(),
            variables={
                "_asterisk_redhat_sound_candidates": {
                    "results": [
                        {
                            "item": "asterisk-sounds-core-es-gsm",
                            "rc": 0,
                            "stdout": "asterisk-sounds-core-es-gsm\n",
                        },
                        {
                            "item": "asterisk-sounds-core-xx-gsm",
                            "rc": 0,
                            "stdout": "  \n",
                        },
                        {
                            "item": "asterisk-sounds-core-err-gsm",
                            "rc": 1,
                            "stdout": "asterisk-sounds-core-err-gsm\n",
                        },
                    ]
                }
            },
        )
        self.assertEqual(
            redhat_templar.template(trust_as_template(redhat_expr)),
            ["asterisk-sounds-core-es-gsm"],
        )

    def test_deployment_configs_include_dialplan_language_and_env(self):
        repo_root = ANSIBLE.parent.parent

        deploy_defaults = load_yaml(ANSIBLE / "roles" / "deploy_py-phone-caller" / "defaults" / "main.yml")
        self.assertEqual(
            deploy_defaults["py_phone_caller_config_defaults"]["asterisk_call"]["dialplan_language"], "en"
        )

        on_vm_cfg = load_yaml(ANSIBLE / "on-vm_py-phone-caller" / "group_vars" / "app_servers" / "config.yml")
        self.assertEqual(on_vm_cfg["py_phone_caller_config"]["asterisk_call"]["dialplan_language"], "en")

        combined = (ANSIBLE / "tasks" / "combined_pbx.yml").read_text()
        self.assertIn("asterisk_dialplan_language", combined)

        rh_template = (ANSIBLE / "rh" / "caller_config.toml.jinja2").read_text()
        self.assertIn("dialplan_language", rh_template)
        rh_vars = load_yaml(ANSIBLE / "rh" / "py_phone_caller_vars_file.yml")
        self.assertEqual(rh_vars["dialplan_language"], "en")

        k8s_cfg = (repo_root / "deploy" / "k8s" / "04_caller_config.yml").read_text()
        self.assertIn('dialplan_language = "en"', k8s_cfg)

        helm_values = load_yaml(repo_root / "deploy" / "helm" / "py-phone-caller" / "values.yaml")
        self.assertEqual(helm_values["asterisk"]["dialplanLanguage"], "en")
        helm_cm = (repo_root / "deploy" / "helm" / "py-phone-caller" / "templates" / "configmap.yaml").read_text()
        self.assertIn("dialplan_language =", helm_cm)
        self.assertIn(".Values.asterisk.dialplanLanguage", helm_cm)

        # Compose env files are gitignored; validate the tracked source TOML and actual generator output.
        settings_toml = repo_root / "src" / "config" / "settings.toml"
        with settings_toml.open("rb") as fh:
            parsed_settings = tomllib.load(fh)
        self.assertEqual(parsed_settings["asterisk_call"]["dialplan_language"], "en")
        self.assertEqual(parsed_settings["asterisk_call"]["call_flow_mode"], "basic")
        self.assertEqual(parsed_settings["asterisk_call"]["call_flow_max_repeats"], 3)

        generator = repo_root / "assets" / "scripts" / "config" / "toml_to_dynaconf_env.py"
        gen_result = subprocess.run(
            [sys.executable, str(generator), "--input", str(settings_toml)],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(gen_result.returncode, 0, gen_result.stderr)
        self.assertIn('DYNACONF_ASTERISK_CALL__DIALPLAN_LANGUAGE="en"', gen_result.stdout)
        self.assertIn('DYNACONF_ASTERISK_CALL__CALL_FLOW_MODE="basic"', gen_result.stdout)
        self.assertIn("DYNACONF_ASTERISK_CALL__CALL_FLOW_MAX_REPEATS=3", gen_result.stdout)

    def test_selective_partials_and_tags_protect_sip_ari_iax(self):
        self.assertEqual(
            self.defaults["asterisk_managed_partials"],
            ["extensions", "pjsip", "ari", "iax"],
        )

        # main.yml must route selective tags without apply-leaking them onto untagged tasks.
        main = tasks("main.yml")
        by_name = {t["name"]: t for t in main}
        self.assertEqual(by_name["Load OS-specific variables for {{ ansible_facts['os_family'] }}"]["tags"], ["always"])
        self.assertEqual(by_name["Validate PBX inputs before changing the host"]["ansible.builtin.include_tasks"], "preflight.yml")
        self.assertEqual(set(by_name["Validate PBX inputs before changing the host"]["tags"]), {"asterisk_sounds", "asterisk_dialplan"})
        self.assertEqual(by_name["Install Asterisk for {{ ansible_facts['os_family'] }}"]["tags"], ["asterisk_sounds"])
        self.assertEqual(set(by_name["Configure Asterisk and Deploy Audio"]["tags"]), {"asterisk_sounds", "asterisk_dialplan"})
        self.assertEqual(by_name["Apply pending Asterisk configuration reloads immediately"]["tags"], ["asterisk_dialplan"])
        for name in (
            "Check RPM provider ownership before legacy sound preflight",
            "Ensure Asterisk group exists",
            "Ensure Asterisk user exists",
        ):
            self.assertNotIn("tags", by_name[name], name)

        # install_Debian.yml and install_RedHat.yml: only the 4 best-effort core sound tasks carry asterisk_sounds.
        for filename, split in (("install_Debian.yml", 4), ("install_RedHat.yml", 7)):
            file_tasks = tasks(filename)
            for task in file_tasks[:split]:
                self.assertNotIn("tags", task, f"{filename}: {task['name']}")
            for task in file_tasks[split:]:
                self.assertIn("asterisk_sounds", task.get("tags", []), f"{filename}: {task['name']}")
                self.assertNotIn("asterisk_dialplan", task.get("tags", []), f"{filename}: {task['name']}")

        # configure.yml: sound tasks carry asterisk_sounds; only partial template carries asterisk_dialplan.
        configure_tasks = tasks("configure.yml")
        expected_sound_tasks = {
            "Ensure Asterisk base sounds directory exists",
            "Create custom sounds directory",
            "Create localized custom sounds directories for enabled dialplan languages",
            "Check for missing localized custom audio files on controller",
            "Warn if localized audio files are missing",
            "Deploy localized custom .wav files per language",
            "Deploy default-language fallback custom .wav files to sounds root",
        }
        tagged_sounds = set()
        tagged_dialplan = set()
        for task in configure_tasks:
            task_tags = set(task.get("tags", []))
            if "asterisk_sounds" in task_tags:
                tagged_sounds.add(task["name"])
                self.assertNotIn("notify", task, task["name"])
            if "asterisk_dialplan" in task_tags:
                tagged_dialplan.add(task["name"])
        self.assertEqual(tagged_sounds, expected_sound_tasks)
        self.assertEqual(tagged_dialplan, {"Deploy Py-Phone-Caller partial configurations"})

        partial_task = next(t for t in configure_tasks if t["name"] == "Deploy Py-Phone-Caller partial configurations")
        self.assertEqual(
            [item["name"] for item in partial_task["loop"]],
            ["extensions", "pjsip", "ari", "iax"],
        )
        self.assertIn("asterisk_managed_partials", partial_task["when"])
        self.assertEqual(partial_task["notify"], "reload asterisk")
        self.assertIs(partial_task["no_log"], True)
        self.assertIs(partial_task["diff"], False)

        # site.yml: standalone PBX tasks allow asterisk_sounds/asterisk_dialplan traversal without apply-leaking into role.
        site_tasks = load_yaml(ANSIBLE / "site.yml")[0]["tasks"]
        aliases_task = next(t for t in site_tasks if t["name"] == "Apply compatible PBX aliases only for selected PBX")
        pbx_role_task = next(t for t in site_tasks if t["name"] == "Deploy standalone PBX using its own inventory variables")
        for tag in ("asterisk", "asterisk_sounds", "asterisk_dialplan"):
            self.assertIn(tag, aliases_task["tags"])
            self.assertIn(tag, aliases_task["ansible.builtin.include_tasks"]["apply"]["tags"])
            self.assertIn(tag, pbx_role_task["tags"])
        self.assertNotIn("apply", pbx_role_task["ansible.builtin.include_role"])


class PbxDisposableAssertionTests(unittest.TestCase):
    def setUp(self):
        playbook = load_yaml(ANSIBLE / "tests" / "pbx-disposable.yml")
        task = next(task for task in playbook[-1]["tasks"]
                    if task["name"] == "Require the loaded PJSIP endpoint and configured context")
        self.assertTrue(task["no_log"])
        self.assertEqual(len(task["ansible.builtin.assert"]["that"]), 2)
        environment = Environment(undefined=StrictUndefined)
        environment.tests["search"] = search
        environment.filters["regex_escape"] = regex_escape
        self.assertions = [environment.compile_expression(expression)
                           for expression in task["ansible.builtin.assert"]["that"]]

    def test_pjsip_endpoint_cli_formats_and_strict_boundary(self):
        cases = [
            ("without-caller-id", 2500,
             "Endpoint:  2500                                                 Unavailable   0 of inf", True),
            ("with-caller-id", 2500, "Endpoint:  2500/2500     Unavailable   0 of inf", True),
            ("longer-extension", 2500, "Endpoint:  25001     Unavailable   0 of inf", False),
            ("longer-extension-with-caller-id", 2500, "Endpoint:  25001/2500     Unavailable   0 of inf", False),
            ("adjacent-suffix", 2500, "Endpoint:  2500-other     Unavailable   0 of inf", False),
            ("wrong-extension", 2500, "Endpoint:  2600/2500     Unavailable   0 of inf", False),
            ("missing-endpoint", 2500, "Unable to find object 2500.", False),
            ("literal-endpoint", "local.2500", "Endpoint:  local.2500     Unavailable   0 of inf", True),
            ("not-a-regex", "local.2500", "Endpoint:  localX2500/2500     Unavailable   0 of inf", False),
        ]
        for name, extension, endpoint, succeeds in cases:
            with self.subTest(case=name):
                variables = {
                    "local_sip_exten": extension,
                    "pbx_test_pjsip": {"stdout": endpoint + "\n context : py-phone-caller\n"},
                }
                self.assertEqual(self.assertions[0](**variables), succeeds)
                self.assertTrue(self.assertions[1](**variables))

    def test_pjsip_context_must_still_match(self):
        for context, succeeds in (("py-phone-caller", True), ("other", False), ("py-phone-caller-other", False)):
            with self.subTest(context=context):
                variables = {
                    "local_sip_exten": 2500,
                    "pbx_test_pjsip": {"stdout": f"Endpoint:  2500/2500     Unavailable   0 of inf\n context : {context}\n"},
                }
                self.assertTrue(self.assertions[0](**variables))
                self.assertEqual(self.assertions[1](**variables), succeeds)


class PbxOfflineAnsibleTests(unittest.TestCase):
    """Run real Ansible locally; configuration edits target disposable fixtures only."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix=".pbx-offline-", dir=ROLE)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.inventory = self.root / "inventory" / "hosts.yml"
        self.inventory.parent.mkdir()
        self.inventory.write_text(yaml.safe_dump({
            "all": {"hosts": {"pbx-offline": {
                "ansible_connection": "local",
                "ansible_python_interpreter": sys.executable,
            }}}
        }))
        self.config = self.root / "ansible.cfg"
        self.config.write_text(
            "[defaults]\n"
            f"roles_path = {ANSIBLE / 'roles'}\n"
            f"collections_path = {ANSIBLE / '.collections'}\n"
            "host_key_checking = True\n"
            "retry_files_enabled = False\n"
        )
        self.environment = {key: value for key, value in os.environ.items() if not key.startswith("ANSIBLE_")}
        self.environment.update({
            "ANSIBLE_CONFIG": str(self.config),
            "ANSIBLE_LOCAL_TEMP": str(self.root / "local-tmp"),
            "ANSIBLE_REMOTE_TEMP": str(self.root / "remote-tmp"),
            "ANSIBLE_LOG_PATH": str(self.root / "ansible.log"),
            "ANSIBLE_NOCOLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        })

    def run_playbook(self, playbook, *arguments):
        return subprocess.run(
            [sys.executable, "-B", "-m", "ansible.cli.playbook", "-i", str(self.inventory), str(playbook), *arguments],
            cwd=self.root, env=self.environment, capture_output=True, text=True, timeout=45,
        )

    def test_real_preflight_accepts_valid_pins_and_rejects_missing_or_malformed_pins(self):
        defaults = load_yaml(ROLE / "defaults" / "main.yml")
        cases = [
            ("missing", "RedHat", "1.6.1", "", False, False),
            ("malformed", "RedHat", "1.6.1", "not-a-digest", False, False),
            ("wrong-type", "RedHat", "1.6.1", 123, False, False),
            ("mutable", "RedHat", "current", "a" * 64, False, False),
            ("valid", "RedHat", "1.6.1", "a" * 64, False, True),
            ("installed", "RedHat", "1.6.1", "", True, True),
            ("debian", "Debian", "1.6.1", "", False, True),
        ]
        for name, family, version, checksum, installed, succeeds in cases:
            with self.subTest(case=name):
                sounds = self.root / name
                sounds.mkdir()
                if installed:
                    (sounds / "beep.wav").write_bytes(b"synthetic fixture, not real audio")
                playbook = self.root / f"{name}.yml"
                playbook.write_text(yaml.safe_dump([{
                    "name": "Validate synthetic PBX inputs without host changes",
                    "hosts": "all", "gather_facts": False,
                    "vars": defaults | {
                        "ansible_facts": {"os_family": family},
                        "asterisk_sounds_dir": str(sounds),
                        "asterisk_core_sounds_version": version,
                        "asterisk_core_sounds_sha256": checksum,
                    },
                    "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks" / "preflight.yml")}],
                }]))
                result = self.run_playbook(playbook, "--check", "--diff")
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode == 0, succeeds, output)
                self.assertRegex(output, r"changed=0\s")
                if not succeeds:
                    self.assertIn("Require a pinned verified core sounds release", output)

    def test_allstarlink_preflight_contract(self):
        defaults = load_yaml(ROLE / "defaults" / "main.yml")
        facts = {"os_family": "Debian", "distribution": "Debian", "distribution_major_version": "13", "architecture": "x86_64"}
        base = defaults | {"ansible_facts": facts, "asterisk_package_provider": "allstarlink",
                           "asterisk_http_bindaddr": "127.0.0.1", "ari_password": "PBX_SYNTHETIC_PREFLIGHT_SECRET"}
        cases = [
            ({}, True),
            ({"ansible_facts": facts | {"architecture": "aarch64"}}, True),
            ({"ansible_facts": facts | {"architecture": "armv7l"}}, False),
            ({"ansible_facts": facts | {"distribution": "Ubuntu"}}, False),
            ({"ansible_facts": facts | {"distribution_major_version": "12"}}, False),
            ({"asterisk_package_provider": "automatic"}, False),
            ({"asterisk_allstarlink_version": "latest"}, False),
            ({"asterisk_allstarlink_version": 22}, False),
            ({"asterisk_http_bindaddr": "0.0.0.0"}, False),
            ({"ari_password": "CHANGE_ME"}, False),
            ({"ari_password": "PBX_SYNTHETIC\nINJECTION"}, False),
        ]
        for number, (overrides, succeeds) in enumerate(cases):
            with self.subTest(case=number):
                playbook = self.root / "allstarlink-preflight.yml"
                playbook.write_text(yaml.safe_dump([{
                    "name": "Validate AllStarLink inputs without host changes",
                    "hosts": "all", "gather_facts": False, "vars": base | overrides,
                    "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/preflight.yml")}],
                }]))
                result = self.run_playbook(playbook, "--check", "--diff")
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode == 0, succeeds, output)
                self.assertRegex(output, r"changed=0\s")
                self.assertNotIn("PBX_SYNTHETIC", output)

    def test_all_pbx_task_files_pass_real_ansible_syntax_check(self):
        playbook = self.root / "syntax.yml"
        playbook.write_text(yaml.safe_dump([{
            "name": "Syntax check PBX tasks only", "hosts": "all", "gather_facts": False,
            "vars": {"ansible_facts": {"os_family": "Debian"}},
            "roles": ["asterisk_py_phone_caller"],
            "tasks": [{"ansible.builtin.import_tasks": str(path)} for path in sorted((ROLE / "tasks").iterdir()) if path.name != "main.yml"],
        }]))
        result = self.run_playbook(playbook, "--syntax-check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_ubuntu_2604_iax_preflight_and_render(self):
        defaults = load_yaml(ROLE / "defaults/main.yml")
        base = defaults | {
            "ansible_facts": {"os_family": "Debian", "distribution": "Ubuntu",
                              "distribution_version": "26.04", "distribution_major_version": "26",
                              "architecture": "x86_64"},
            "local_iax": True, "local_iax_exten": 2600,
            "local_iax_pass": "SYNTHETIC_IAX_SECRET_1234",
            "asterisk_iax_bindaddr": "127.0.0.1", "asterisk_iax_bindport": 4569,
            "asterisk_sip_trunk_enabled": False,
        }
        cases = [
            ({}, True),
            ({"asterisk_iax_bindaddr": "10.20.30.40", "asterisk_iax_bindport": 14569}, True),
            ({"asterisk_iax_bindaddr": "172.16.1.5"}, True),
            ({"asterisk_iax_bindaddr": "192.168.1.5"}, True),
            ({"asterisk_iax_bindaddr": "0.0.0.0"}, False),
            ({"asterisk_iax_bindaddr": "8.8.8.8"}, False),
            ({"asterisk_iax_bindaddr": "172.32.0.1"}, False),
            ({"asterisk_iax_bindaddr": "10.0.0.999"}, False),
            ({"asterisk_iax_bindaddr": "10.0.0.001"}, False),
            ({"asterisk_iax_bindport": 65536}, False),
            ({"asterisk_iax_bindport": "4569\nbindaddr=0.0.0.0"}, False),
            ({"local_iax": "true"}, False),
            ({"local_iax_pass": "change_me"}, False),
            ({"local_iax_pass": "SYNTHETIC_IAX_SECRET\n[general]"}, False),
            ({"local_iax_pass": "SYNTHETIC_IAX_SECRET;comment"}, False),
            ({"local_iax_exten": "2600\n[general]"}, False),
            ({"asterisk_package_provider": "allstarlink"}, False),
        ]
        for number, (overrides, succeeds) in enumerate(cases):
            with self.subTest(case=number):
                playbook = self.root / "ubuntu-preflight.yml"
                playbook.write_text(yaml.safe_dump([{
                    "name": "Validate Ubuntu and IAX without host changes",
                    "hosts": "all", "gather_facts": False, "vars": base | overrides,
                    "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/preflight.yml")}, {
                        "name": "Render both protocol partials without writing configuration",
                        "ansible.builtin.assert": {"that": [
                            "'secret=SYNTHETIC_IAX_SECRET_1234' in lookup('template', '" + str(ROLE / "templates/iax.conf.j2") + "')",
                            "'protocol=udp' in lookup('template', '" + str(ROLE / "templates/pjsip.conf.j2") + "')",
                        ]}, "no_log": True,
                    }],
                }]))
                result = self.run_playbook(playbook, "--check", "--diff")
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode == 0, succeeds, output)
                self.assertRegex(output, r"changed=0\s")
                self.assertNotIn("SYNTHETIC_IAX_SECRET", output)
                self.assertNotIn("SYNTHETIC_IAX_SECRET", (self.root / "ansible.log").read_text())
                if not succeeds:
                    self.assertNotIn("TASK [Render both protocol partials", output)

    def test_distro_missing_package_fails_without_mutation(self):
        assertion = tasks("distro_package_check.yml")[-1]
        for policy, succeeds in [
            ("asterisk:\n  Installed: (none)\n  Candidate: 1:22.5.2~dfsg+~cs6.15.60671435-1\n", True),
            ("asterisk:\n  Installed: (none)\n  Candidate: (none)\n", False),
            ("", False),
        ]:
            with self.subTest(policy=policy):
                playbook = self.root / "package-policy.yml"
                playbook.write_text(yaml.safe_dump([{
                    "name": "Validate synthetic APT metadata only", "hosts": "all", "gather_facts": False,
                    "vars": {"asterisk_py_phone_caller_distro_candidates": {
                        "results": [{"item": "asterisk", "rc": 0, "stdout": policy}]}},
                    "tasks": [assertion],
                }]))
                result = self.run_playbook(playbook, "--check", "--diff")
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode == 0, succeeds, output)
                self.assertRegex(output, r"changed=0\s")
                if not succeeds:
                    self.assertIn("externally managed PBX", output)

    def test_distro_iax_configuration_preserves_includes_and_is_idempotent(self):
        defaults = load_yaml(ROLE / "defaults/main.yml")
        configuration = self.root / "asterisk"
        configuration.mkdir()
        for name in ("extensions", "pjsip", "ari", "iax"):
            (configuration / f"{name}.conf").write_text(
                "[general]\n; preserve this administrator comment\n"
                "[unrelated]\nsecret=SYNTHETIC_EXISTING_SECRET\n"
            )
        (configuration / "modules.conf").write_text("[modules]\nautoload=yes\nnoload => chan_iax2.so\n")
        selected = []
        for task in tasks("configure.yml"):
            if task["name"] in (
                "Deploy Py-Phone-Caller partial configurations",
                "Inject Includes into main configuration files",
                "Select IAX2 explicitly without replacing distribution module configuration",
                "Configure the private distribution IAX listener before service startup",
            ):
                selected.append({key: value for key, value in task.items() if key != "notify"})
        selected[0]["ansible.builtin.template"]["src"] = str(ROLE / "templates") + "/{{ item.src }}"
        playbook = self.root / "configure-iax.yml"
        playbook.write_text(yaml.safe_dump([{
            "name": "Edit temporary PBX fixtures only; never invoke service handlers",
            "hosts": "all", "gather_facts": False,
            "vars": defaults | {
                "local_sip": True, "local_sip_exten": 2500,
                "local_sip_pass": "SYNTHETIC_SIP_SECRET_1234",
                "local_iax": True, "local_iax_exten": 2600,
                "local_iax_pass": "SYNTHETIC_IAX_SECRET_1234",
                "asterisk_sip_trunk_enabled": False,
                "asterisk_iax_bindaddr": "10.20.30.40", "asterisk_iax_bindport": 14569,
                "asterisk_conf_dir": str(configuration),
                "asterisk_user": str(os.getuid()), "asterisk_group": str(os.getgid()),
                "modules_conf_stat": {"stat": {"exists": True}},
            }, "tasks": selected,
        }]))
        for rerun in (False, True):
            result = self.run_playbook(playbook, "--diff")
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            if rerun:
                self.assertRegex(output, r"changed=0\s")
            for secret in ("SYNTHETIC_EXISTING_SECRET", "SYNTHETIC_SIP_SECRET_1234", "SYNTHETIC_IAX_SECRET_1234"):
                self.assertNotIn(secret, output)
                self.assertNotIn(secret, (self.root / "ansible.log").read_text())
        for name in ("extensions", "pjsip", "ari", "iax"):
            content = (configuration / f"{name}.conf").read_text()
            self.assertEqual(content.count(f"#include {name}_py_phone_caller.conf"), 1)
            self.assertIn("secret=SYNTHETIC_EXISTING_SECRET", content)
            self.assertIn("; preserve this administrator comment", content)
            self.assertEqual((configuration / f"{name}_py_phone_caller.conf").stat().st_mode & 0o777, 0o640)
        iax = (configuration / "iax.conf").read_text()
        self.assertIn("bindaddr=10.20.30.40", iax)
        self.assertIn("bindport=14569", iax)
        self.assertIn("\nload => chan_iax2.so\n", (configuration / "modules.conf").read_text())
        self.assertNotIn("noload => chan_iax2.so", (configuration / "modules.conf").read_text())
        for rerun in (False, True):
            result = self.run_playbook(playbook, "--diff", "-e", '{"local_iax": false}')
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            if rerun:
                self.assertRegex(output, r"changed=0\s")
        self.assertNotIn("secret=", (configuration / "iax_py_phone_caller.conf").read_text())
        self.assertIn("noload => chan_iax2.so", (configuration / "modules.conf").read_text())

    def test_wrapper_keeps_inventory_and_playbook_adjacent_group_vars(self):
        config = configparser.ConfigParser()
        config.read(LEGACY / "ansible.cfg")
        plugins = self.root / "roles" / "asterisk_py_phone_caller" / "vars_plugins"
        plugins.mkdir(parents=True)
        (plugins / "pbx_legacy_vars.py").write_text((ROLE / "vars_plugins" / "pbx_legacy_vars.py").read_text())
        with self.config.open("a") as stream:
            stream.write(f"vars_plugins = {plugins}\n")
            stream.write(f"vars_plugins_enabled = {config['defaults']['vars_plugins_enabled']}\n")
        legacy = self.root / "asterisk_py-phone-caller"
        legacy.mkdir()
        wrapper = legacy / "deploy_asterisk.yml"
        wrapper.write_text((LEGACY / "deploy_asterisk.yml").read_text())
        (legacy / "group_vars").mkdir()
        (legacy / "group_vars" / "all.yml").write_text(yaml.safe_dump({
            "vault_ari_password": "synthetic-pbx-ari-sentinel",
        }))
        (legacy / "group_vars" / "unrelated.yml").write_text(yaml.safe_dump({
            "vault_ari_password": "wrong-group-must-not-load",
        }))
        (legacy / "host_vars").mkdir()
        (legacy / "host_vars" / "pbx-offline.yml").write_text(yaml.safe_dump({
            "vault_local_sip_pass": "synthetic-local-sip-sentinel",
        }))
        (self.inventory.parent / "group_vars").mkdir()
        (self.inventory.parent / "group_vars" / "all.yml").write_text(yaml.safe_dump({
            "vault_sip_password": "synthetic-pbx-sip-sentinel",
        }))
        (self.root / "site.yml").write_text(yaml.safe_dump([{
            "name": "Verify only the wrapper contract", "hosts": "{{ stack_hosts }}", "gather_facts": False,
            "tasks": [{
                "name": "Check synthetic wrapper variables",
                "ansible.builtin.assert": {"that": [
                    "stack_deploy_asterisk", "not stack_deploy_python", "not stack_deploy_openalert",
                    "stack_legacy_platform", "local_sip", "local_iax",
                    "local_sip_exten == 2500", "local_iax_exten == 2600",
                    "ari_password == 'synthetic-pbx-ari-sentinel'",
                    "sip_password == 'synthetic-pbx-sip-sentinel'",
                    "local_sip_pass == 'synthetic-local-sip-sentinel'",
                    "python_config is undefined",
                ]},
                "no_log": True,
            }],
        }]))
        result = self.run_playbook(wrapper, "--check", "--diff")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertRegex(output, r"changed=0\s")
        self.assertNotIn("synthetic-pbx-ari-sentinel", output)
        self.assertNotIn("synthetic-pbx-sip-sentinel", output)
        self.assertNotIn("synthetic-local-sip-sentinel", output)
        log = (self.root / "ansible.log").read_text()
        for sentinel in ("synthetic-pbx-ari-sentinel", "synthetic-pbx-sip-sentinel", "synthetic-local-sip-sentinel"):
            self.assertNotIn(sentinel, log)

    def test_exten_1000_preflight_validation(self):
        defaults = load_yaml(ROLE / "defaults/main.yml")
        base = defaults | {
            "ansible_facts": {"os_family": "Debian", "distribution": "Ubuntu",
                              "distribution_version": "26.04", "distribution_major_version": "26",
                              "architecture": "x86_64"},
            "asterisk_sip_trunk_enabled": False,
            "asterisk_sip_exten_1000_enabled": True,
        }
        cases = [
            ("default-1000", {}, True),
            ("custom-numeric-exten", {"asterisk_sip_exten_1000": "1001", "asterisk_sip_exten_1000_password_length": 32}, True),
            ("coexists-with-local-sip-2500", {
                "local_sip": True, "local_sip_exten": 2500, "local_sip_pass": "SYNTHETIC_SIP_SECRET_1234",
            }, True),
            ("collides-with-local-sip", {
                "local_sip": True, "local_sip_exten": 1000, "local_sip_pass": "SYNTHETIC_SIP_SECRET_1234",
            }, False),
            ("collides-with-local-iax", {
                "local_iax": True, "local_iax_exten": 1000, "local_iax_pass": "SYNTHETIC_IAX_SECRET_1234",
            }, False),
            ("collides-with-asterisk-extension", {"asterisk_sip_exten_1000": "3216"}, False),
            ("non-numeric-exten", {"asterisk_sip_exten_1000": "ext1000"}, False),
            ("non-boolean-enabled", {"asterisk_sip_exten_1000_enabled": "true"}, False),
            ("short-password-length", {"asterisk_sip_exten_1000_password_length": 15}, False),
            ("long-password-length", {"asterisk_sip_exten_1000_password_length": 129}, False),
            ("negative-qualify", {"asterisk_sip_exten_1000_qualify_frequency": -1}, False),
        ]
        for name, overrides, succeeds in cases:
            with self.subTest(case=name):
                playbook = self.root / f"exten-1000-preflight-{name}.yml"
                playbook.write_text(yaml.safe_dump([{
                    "name": "Validate exten 1000 preflight",
                    "hosts": "all", "gather_facts": False, "vars": base | overrides,
                    "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/preflight.yml")}],
                }]))
                result = self.run_playbook(playbook, "--check", "--diff")
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode == 0, succeeds, output)
                self.assertRegex(output, r"changed=0\s")

    def test_exten_1000_random_password_logging_idempotency_and_rotation(self):
        import re

        defaults = load_yaml(ROLE / "defaults/main.yml")
        configuration = self.root / "asterisk-exten-1000"
        configuration.mkdir()
        for name in ("extensions", "pjsip", "ari", "iax"):
            (configuration / f"{name}.conf").write_text(
                "[general]\n; preserve admin comment\n[unrelated]\nsecret=SYNTHETIC_EXISTING_SECRET\n"
            )
        selected_names = {
            "Check existing PJSIP partial configuration for local extension 1000",
            "Read existing PJSIP partial configuration to preserve extension 1000 password",
            "Resolve or generate random password for local SIP extension 1000",
            "Deploy Py-Phone-Caller partial configurations",
            "Inject Includes into main configuration files",
            "Report ready-to-use local SIP extension credentials",
        }
        selected = []
        for task in tasks("configure.yml"):
            if task["name"] in selected_names:
                cleaned = {key: value for key, value in task.items() if key != "notify"}
                if "ansible.builtin.template" in cleaned:
                    cleaned["ansible.builtin.template"] = dict(cleaned["ansible.builtin.template"])
                    cleaned["ansible.builtin.template"]["src"] = str(ROLE / "templates") + "/{{ item.src }}"
                selected.append(cleaned)
        self.assertEqual(len(selected), len(selected_names))

        # Wrap tasks in a synthetic role included with apply: {no_log: True, diff: False}
        # to verify the explicit no_log: false on credential reporting works under combined_pbx.yml.
        mini_role = self.root / "roles" / "exten1000_test" / "tasks"
        mini_role.mkdir(parents=True)
        (mini_role / "main.yml").write_text(yaml.safe_dump(selected))
        self.config.write_text(
            self.config.read_text().replace(
                f"roles_path = {ANSIBLE / 'roles'}",
                f"roles_path = {self.root / 'roles'}:{ANSIBLE / 'roles'}",
            )
        )

        playbook = self.root / "configure-exten-1000.yml"
        playbook.write_text(yaml.safe_dump([{
            "name": "Configure exten 1000 under combined_pbx apply no_log",
            "hosts": "all", "gather_facts": False,
            "vars": defaults | {
                "asterisk_sip_trunk_enabled": False,
                "asterisk_sip_bindaddr": "0.0.0.0:5060",
                "local_sip": True,
                "local_sip_exten": 2500,
                "local_sip_pass": "SYNTHETIC_SIP_SECRET_1234",
                "asterisk_sip_exten_1000_enabled": True,
                "asterisk_conf_dir": str(configuration),
                "asterisk_user": str(os.getuid()),
                "asterisk_group": str(os.getgid()),
            },
            "tasks": [{
                "name": "Include exten 1000 tasks with combined_pbx apply no_log",
                "ansible.builtin.include_role": {
                    "name": "exten1000_test",
                    "apply": {"no_log": True, "diff": False},
                },
            }],
        }]))

        # Run 1: fresh generation + log reporting
        first = self.run_playbook(playbook)
        first_out = first.stdout + first.stderr
        self.assertEqual(first.returncode, 0, first_out)
        match = re.search(r"SIP password: ([A-Za-z0-9]{24})", first_out)
        self.assertIsNotNone(match, first_out)
        generated_pw = match.group(1)
        self.assertIn("Local SIP extension ready: 1000", first_out)
        self.assertIn("SIP password source: generated (new random password)", first_out)
        # Other secrets must remain redacted
        self.assertNotIn("SYNTHETIC_SIP_SECRET_1234", first_out)
        self.assertNotIn("SYNTHETIC_EXISTING_SECRET", first_out)

        pjsip_text = (configuration / "pjsip_py_phone_caller.conf").read_text()
        self.assertIn(f"password={generated_pw}", pjsip_text)
        self.assertIn("qualify_frequency=0", pjsip_text)
        self.assertIn("dtmf_mode=auto", pjsip_text)
        self.assertIn("force_rport=yes", pjsip_text)
        self.assertEqual((configuration / "pjsip_py_phone_caller.conf").stat().st_mode & 0o777, 0o640)
        exten_text = (configuration / "extensions_py_phone_caller.conf").read_text()
        self.assertIn("exten => 1000,1", exten_text)

        # Run 2: idempotent rerun preserves exact password and changed=0
        second = self.run_playbook(playbook)
        second_out = second.stdout + second.stderr
        self.assertEqual(second.returncode, 0, second_out)
        self.assertRegex(second_out, r"changed=0\s")
        self.assertIn(f"SIP password: {generated_pw}", second_out)
        self.assertIn("SIP password source: existing (preserved from pjsip_py_phone_caller.conf)", second_out)
        self.assertIn(f"password={generated_pw}", (configuration / "pjsip_py_phone_caller.conf").read_text())

        # Run 3: explicit password rotation generates a distinct password
        rotated = self.run_playbook(playbook, "-e", '{"asterisk_sip_exten_1000_rotate_password": true}')
        rotated_out = rotated.stdout + rotated.stderr
        self.assertEqual(rotated.returncode, 0, rotated_out)
        rotated_match = re.search(r"SIP password: ([A-Za-z0-9]{24})", rotated_out)
        self.assertIsNotNone(rotated_match, rotated_out)
        rotated_pw = rotated_match.group(1)
        self.assertNotEqual(rotated_pw, generated_pw)
        self.assertIn("SIP password source: rotated (new random password)", rotated_out)
        self.assertIn(f"password={rotated_pw}", (configuration / "pjsip_py_phone_caller.conf").read_text())

        # Run 4: disabling log reporting suppresses password from output while staying changed=0
        silent = self.run_playbook(playbook, "-e", '{"asterisk_sip_exten_1000_log_password": false}')
        silent_out = silent.stdout + silent.stderr
        self.assertEqual(silent.returncode, 0, silent_out)
        self.assertRegex(silent_out, r"changed=0\s")
        self.assertNotIn(rotated_pw, silent_out)

    def test_dialplan_language_preflight_validation(self):
        defaults = load_yaml(ROLE / "defaults/main.yml")
        base = defaults | {
            "ansible_facts": {"os_family": "Debian", "distribution": "Debian",
                              "distribution_major_version": "13", "architecture": "x86_64"},
            "asterisk_sip_trunk_enabled": False,
        }
        # Batch valid cases into a single playbook to minimize Ansible startup overhead.
        valid_playbook = self.root / "dialplan-lang-preflight-valid.yml"
        valid_playbook.write_text(yaml.safe_dump([
            {
                "name": "Validate dialplan language preflight (default-en)",
                "hosts": "all", "gather_facts": False, "vars": base,
                "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/preflight.yml")}],
            },
            {
                "name": "Validate dialplan language preflight (custom-es-subset)",
                "hosts": "all", "gather_facts": False,
                "vars": base | {"asterisk_dialplan_language": "es", "asterisk_dialplan_languages": ["en", "es"]},
                "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/preflight.yml")}],
            },
            {
                "name": "Validate dialplan language preflight (canonical-pt_PT)",
                "hosts": "all", "gather_facts": False,
                "vars": base | {"asterisk_dialplan_language": "pt_PT", "asterisk_dialplan_languages": ["en", "pt_PT"]},
                "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/preflight.yml")}],
            },
            {
                "name": "Validate dialplan language preflight (canonical-pt_BR)",
                "hosts": "all", "gather_facts": False,
                "vars": base | {"asterisk_dialplan_language": "pt_BR", "asterisk_dialplan_languages": ["en", "pt_PT", "pt_BR"]},
                "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/preflight.yml")}],
            },
        ]))
        valid_result = self.run_playbook(valid_playbook, "--check", "--diff")
        valid_output = valid_result.stdout + valid_result.stderr
        self.assertEqual(valid_result.returncode, 0, valid_output)
        self.assertRegex(valid_output, r"changed=0\s")

        invalid_cases = [
            ("unsupported-default", {"asterisk_dialplan_language": "klingon"}),
            ("noncanonical-pt-case", {"asterisk_dialplan_language": "pt_pt", "asterisk_dialplan_languages": ["en", "pt_PT"]}),
            ("noncanonical-pt-list-case", {"asterisk_dialplan_language": "en", "asterisk_dialplan_languages": ["en", "pt_br"]}),
            ("default-not-in-enabled", {"asterisk_dialplan_language": "fr", "asterisk_dialplan_languages": ["en", "es"]}),
            ("relative-sounds-base", {"asterisk_sounds_base_dir": "relative/sounds"}),
            ("non-boolean-core-packs", {"asterisk_install_core_sound_languages": "yes"}),
        ]
        for name, overrides in invalid_cases:
            with self.subTest(case=name):
                playbook = self.root / f"dialplan-lang-preflight-{name}.yml"
                playbook.write_text(yaml.safe_dump([{
                    "name": "Validate dialplan language preflight",
                    "hosts": "all", "gather_facts": False, "vars": base | overrides,
                    "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/preflight.yml")}],
                }]))
                result = self.run_playbook(playbook, "--check", "--diff")
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertRegex(output, r"changed=0\s")

    def test_multilanguage_sound_deployment_and_ownership_idempotent(self):
        defaults = load_yaml(ROLE / "defaults/main.yml")
        selected_names = {
            "Ensure Asterisk base sounds directory exists",
            "Create custom sounds directory",
            "Create localized custom sounds directories for enabled dialplan languages",
            "Check for missing localized custom audio files on controller",
            "Warn if localized audio files are missing",
            "Deploy localized custom .wav files per language",
            "Deploy default-language fallback custom .wav files to sounds root",
        }
        selected = []
        for task in tasks("configure.yml"):
            if task["name"] in selected_names:
                cleaned = dict(task)
                if "ansible.builtin.copy" in cleaned:
                    cleaned["ansible.builtin.copy"] = dict(cleaned["ansible.builtin.copy"])
                    cleaned["ansible.builtin.copy"]["src"] = str(ROLE / "files") + "/" + cleaned["ansible.builtin.copy"]["src"]
                selected.append(cleaned)
        self.assertEqual(len(selected), len(selected_names))

        # 1. Debian / RedHat distro layout: base dir is package-managed (mode preserved),
        # English core sounds live in sounds/en/ (Asterisk fileexists_core falls back to en/).
        distro_base = self.root / "distro-sounds"
        distro_base.mkdir()
        os.chmod(distro_base, 0o750)
        (distro_base / "en" / "silence").mkdir(parents=True)
        (distro_base / "en" / "beep.wav").write_bytes(b"RIFF" + b"\x00" * 64)
        (distro_base / "en" / "silence" / "1.wav").write_bytes(b"RIFF" + b"\x00" * 64)

        # 2. Tucny layout: asterisk_sounds_dir == asterisk_sounds_base_dir; RPM sounds stay intact.
        tucny_base = self.root / "tucny-sounds"
        (tucny_base / "silence").mkdir(parents=True)
        (tucny_base / "beep.wav").write_bytes(b"TUCNY-RPM-BEEP" + b"\x00" * 64)
        (tucny_base / "silence" / "1.wav").write_bytes(b"TUCNY-RPM-SILENCE" + b"\x00" * 64)

        playbook = self.root / "deploy-sounds-both-layouts.yml"
        playbook.write_text(yaml.safe_dump([
            {
                "name": "Deploy localized prompts without mutating distro sounds root permissions",
                "hosts": "all", "gather_facts": False,
                "vars": defaults | {
                    "role_path": str(ROLE),
                    "asterisk_sounds_base_dir": str(distro_base),
                    "asterisk_sounds_dir": str(distro_base / "en"),
                    "asterisk_dialplan_languages": ["en", "de", "pt_PT"],
                    "asterisk_user": str(os.getuid()),
                    "asterisk_group": str(os.getgid()),
                },
                "tasks": selected,
            },
            {
                "name": "Deploy localized prompts preserving Tucny root layout and RPM sounds",
                "hosts": "all", "gather_facts": False,
                "vars": defaults | {
                    "role_path": str(ROLE),
                    "asterisk_sounds_base_dir": str(tucny_base),
                    "asterisk_sounds_dir": str(tucny_base),
                    "asterisk_dialplan_languages": ["en", "zh", "pt_BR"],
                    "asterisk_user": str(os.getuid()),
                    "asterisk_group": str(os.getgid()),
                },
                "tasks": selected,
            },
        ]))
        for rerun in (False, True):
            result = self.run_playbook(playbook)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            if rerun:
                self.assertRegex(output, r"changed=0\s")

        # Distro sounds root permissions must remain untouched (0750), while <lang> dirs are 0755.
        self.assertEqual(distro_base.stat().st_mode & 0o777, 0o750)
        for lang in ("en", "de", "pt_PT"):
            self.assertEqual((distro_base / lang).stat().st_mode & 0o777, 0o755)
            for filename in defaults["custom_audio_files"]:
                deployed = distro_base / lang / filename
                self.assertTrue(deployed.is_file(), f"Missing deployed file: {deployed}")
                self.assertGreater(deployed.stat().st_size, 44)
        for filename in defaults["custom_audio_files"]:
            self.assertTrue((distro_base / filename).is_file())
        # No unowned symlinks are created in the package-managed sounds root.
        for name in ("beep.wav", "beep.gsm", "silence"):
            self.assertFalse((distro_base / name).exists())
            self.assertFalse((distro_base / name).is_symlink())

        # Tucny keeps asterisk_sounds_dir mode 0755 and preserves RPM-owned root utility sounds.
        self.assertEqual(tucny_base.stat().st_mode & 0o777, 0o755)
        self.assertFalse((tucny_base / "beep.wav").is_symlink())
        self.assertTrue((tucny_base / "beep.wav").read_bytes().startswith(b"TUCNY-RPM-BEEP"))
        self.assertFalse((tucny_base / "silence").is_symlink())
        for lang in ("en", "zh", "pt_BR"):
            self.assertEqual((tucny_base / lang).stat().st_mode & 0o777, 0o755)
            for filename in defaults["custom_audio_files"]:
                self.assertTrue((tucny_base / lang / filename).is_file())

    def test_optional_core_sound_install_skips_in_airgap_non_distro_and_rescues_nonfatally(self):
        defaults = load_yaml(ROLE / "defaults/main.yml")
        debian_vars = load_yaml(ROLE / "vars/Debian.yml")
        redhat_vars = load_yaml(ROLE / "vars/RedHat.yml")

        debian_optional = tasks("install_Debian.yml")[4:]
        redhat_optional = tasks("install_RedHat.yml")[7:]

        # Verify airgapped distro, online AllStarLink, and online Tucny all skip optional packs
        # cleanly (and online rescue recovers non-fatally) in a single Ansible invocation.
        rescue_block = dict(debian_optional[-1])
        rescue_block["block"] = [{
            "name": "Simulate failing optional package install",
            "ansible.builtin.fail": {"msg": "simulated mirror unreachable"},
        }]
        guard_playbook = self.root / "optional-sounds-guards-and-rescue.yml"
        guard_playbook.write_text(yaml.safe_dump([
            {
                "name": "Skip optional Debian & RedHat core sound packs when airgapped",
                "hosts": "all", "gather_facts": False,
                "vars": defaults | debian_vars | {
                    "py_phone_caller_connectivity": "airgapped",
                    "asterisk_package_provider": "distro",
                },
                "tasks": debian_optional + redhat_optional + [{
                    "name": "Assert airgapped mode did not collect optional sound candidates",
                    "ansible.builtin.assert": {
                        "that": ["_asterisk_candidate_sound_packages is not defined"],
                    },
                }],
            },
            {
                "name": "Skip optional Debian core sound packs for pinned AllStarLink provider",
                "hosts": "all", "gather_facts": False,
                "vars": defaults | debian_vars | {
                    "py_phone_caller_connectivity": "online",
                    "asterisk_package_provider": "allstarlink",
                },
                "tasks": debian_optional + [{
                    "name": "Assert AllStarLink skipped optional Debian core sound collection",
                    "ansible.builtin.assert": {
                        "that": ["_asterisk_candidate_sound_packages is not defined"],
                    },
                }],
            },
            {
                "name": "Skip optional RedHat core sound packs for pinned Tucny provider",
                "hosts": "all", "gather_facts": False,
                "vars": defaults | redhat_vars | {
                    "py_phone_caller_connectivity": "online",
                    "asterisk_package_provider": "tucny",
                },
                "tasks": redhat_optional + [{
                    "name": "Assert Tucny skipped optional RedHat core sound collection",
                    "ansible.builtin.assert": {
                        "that": ["_asterisk_candidate_sound_packages is not defined"],
                    },
                }],
            },
            {
                "name": "Rescue optional core sound install failure non-fatally for distro provider",
                "hosts": "all", "gather_facts": False,
                "vars": defaults | debian_vars | {
                    "py_phone_caller_connectivity": "online",
                    "asterisk_package_provider": "distro",
                    "_asterisk_available_sound_packages": ["asterisk-core-sounds-es"],
                },
                "tasks": [rescue_block],
            },
        ]))
        result = self.run_playbook(guard_playbook)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertRegex(output, r"changed=0\s")
        self.assertRegex(output, r"failed=0\s")
        self.assertIn("continuing with bundled localized custom prompts", output)

    def test_selective_tags_and_managed_partials_update_only_dialplan_and_sounds(self):
        defaults = load_yaml(ROLE / "defaults/main.yml")
        conf_dir = self.root / "asterisk-conf"
        conf_dir.mkdir()
        sentinels = {
            "extensions_py_phone_caller.conf": "; old v1.1.0 dialplan without PPC_DIALPLAN_LANG\n",
            "pjsip_py_phone_caller.conf": "[custom-trunk]\npassword=SYNTHETIC_LIVE_TRUNK_SECRET\n",
            "ari_py_phone_caller.conf": "[py-phone-caller]\npassword=SYNTHETIC_LIVE_ARI_SECRET\n",
            "iax_py_phone_caller.conf": "; custom live IAX config\n",
            "extensions.conf": "[general]\n#include extensions_py_phone_caller.conf\n",
            "pjsip.conf": "[general]\n#include pjsip_py_phone_caller.conf\n",
            "ari.conf": "[general]\n#include ari_py_phone_caller.conf\n",
            "iax.conf": "[general]\n#include iax_py_phone_caller.conf\n",
            "modules.conf": "[modules]\nautoload=yes\n",
            "http.conf": "[general]\nenabled=yes\nbindaddr=127.0.0.1\nbindport=8088\n",
        }
        for filename, content in sentinels.items():
            (conf_dir / filename).write_text(content)

        # Mirror Ubuntu 26.04 symlinked /usr/share/asterisk/sounds/en -> en_US_f_Allison.
        sounds_base = self.root / "sounds"
        sounds_base.mkdir()
        (sounds_base / "en_US_f_Allison").mkdir()
        (sounds_base / "en").symlink_to("en_US_f_Allison")

        # Exercise real configure.yml (without service handlers) under --tags asterisk_sounds,asterisk_dialplan
        # with asterisk_managed_partials=["extensions"].
        configure_tasks = []
        for task in tasks("configure.yml"):
            cleaned = {k: v for k, v in task.items() if k != "notify"}
            if "ansible.builtin.template" in cleaned:
                cleaned["ansible.builtin.template"] = dict(cleaned["ansible.builtin.template"])
                cleaned["ansible.builtin.template"]["src"] = str(ROLE / "templates") + "/{{ item.src }}"
            if "ansible.builtin.copy" in cleaned:
                cleaned["ansible.builtin.copy"] = dict(cleaned["ansible.builtin.copy"])
                cleaned["ansible.builtin.copy"]["src"] = str(ROLE / "files") + "/" + cleaned["ansible.builtin.copy"]["src"]
            configure_tasks.append(cleaned)

        playbook = self.root / "selective-dialplan-sounds.yml"
        playbook.write_text(yaml.safe_dump([{
            "name": "Selective sounds and extensions-only dialplan update",
            "hosts": "all",
            "gather_facts": False,
            "vars": defaults | {
                "role_path": str(ROLE),
                "ansible_facts": {"os_family": "Debian"},
                "asterisk_conf_dir": str(conf_dir),
                "asterisk_sounds_base_dir": str(sounds_base),
                "asterisk_sounds_dir": str(sounds_base / "en"),
                "asterisk_dialplan_languages": ["en", "pt_BR"],
                "asterisk_managed_partials": ["extensions"],
                "asterisk_user": str(os.getuid()),
                "asterisk_group": str(os.getgid()),
            },
            "tasks": [
                {"ansible.builtin.include_tasks": str(ROLE / "tasks/preflight.yml"),
                 "tags": ["asterisk_sounds", "asterisk_dialplan"]},
                *configure_tasks,
            ],
        }]))

        for rerun in (False, True):
            result = self.run_playbook(playbook, "--tags", "asterisk_sounds,asterisk_dialplan")
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            if rerun:
                self.assertRegex(output, r"changed=0\s")
            for forbidden_task in (
                "Ensure Asterisk data directories exist",
                "Inject Includes into main configuration files",
                "Disable deprecated chan_sip",
                "Configure HTTP Server settings",
                "Ensure ARI general configuration is enabled",
                "Ensure Asterisk service is started and enabled",
            ):
                self.assertNotIn(forbidden_task, output)
            for secret in ("SYNTHETIC_LIVE_TRUNK_SECRET", "SYNTHETIC_LIVE_ARI_SECRET"):
                self.assertNotIn(secret, output)
                self.assertNotIn(secret, (self.root / "ansible.log").read_text())

        # extensions_py_phone_caller.conf must be updated with multi-language DTMF barge-in dialplan.
        updated_ext = (conf_dir / "extensions_py_phone_caller.conf").read_text()
        self.assertIn("PPC_DIALPLAN_LANG", updated_ext)
        self.assertIn("Set(CHANNEL(language)=${DIALPLAN_LANG})", updated_ext)
        self.assertIn("Read(get,press-4-for-acknowledgement&beep,1,,,5)", updated_ext)
        self.assertIn("Read(get,acknowledgement-extended&beep,1,,,5)", updated_ext)
        self.assertIn("NoOp(Py-Phone-Caller Basic DTMF=${get} READSTATUS=${READSTATUS})", updated_ext)
        self.assertIn("NoOp(Py-Phone-Caller Advanced DTMF=${get} READSTATUS=${READSTATUS})", updated_ext)
        self.assertIn("NoOp(Py-Phone-Caller ESCALATE_RES=${ESC_RES})", updated_ext)
        self.assertIn("NoOp(Py-Phone-Caller ACK_RES=${RES})", updated_ext)
        self.assertIn("Playback(goodbye-message)", updated_ext)
        self.assertNotIn('Read(get,"silence/1",1,,,5)', updated_ext)
        self.assertNotIn("vm-goodbye", updated_ext)

        # SIP/ARI/IAX partials and all main configs must remain byte-for-byte untouched.
        for filename, original in sentinels.items():
            if filename == "extensions_py_phone_caller.conf":
                continue
            self.assertEqual((conf_dir / filename).read_text(), original, f"{filename} was unexpectedly modified")

        # Localized .wav files must be deployed into both symlinked (en) and real dirs (pt_BR).
        self.assertTrue((sounds_base / "en").is_symlink())
        for lang in ("en", "pt_BR"):
            for wav in defaults["custom_audio_files"]:
                deployed = sounds_base / lang / wav
                self.assertTrue(deployed.is_file(), f"Missing {deployed}")
                self.assertGreater(deployed.stat().st_size, 44)
        for wav in defaults["custom_audio_files"]:
            self.assertTrue((sounds_base / wav).is_file())

        # Invalid asterisk_managed_partials must fail in preflight with changed=0.
        for bad_partials in ("extensions", ["extensions", "unknown_partial"]):
            with self.subTest(bad_partials=bad_partials):
                bad_result = self.run_playbook(
                    playbook,
                    "--check",
                    "--tags", "asterisk_dialplan",
                    "-e", json.dumps({"asterisk_managed_partials": bad_partials}),
                )
                bad_output = bad_result.stdout + bad_result.stderr
                self.assertNotEqual(bad_result.returncode, 0, bad_output)
                self.assertRegex(bad_output, r"changed=0\s")

        # Also validate verbatim site.yml selective tag traversal in --check mode with synthetic Ubuntu 26.04 facts.
        (self.root / "tasks").symlink_to(ANSIBLE / "tasks")
        site_play = load_yaml(ANSIBLE / "site.yml")[0]
        site_play["gather_facts"] = False
        site_offline = self.root / "site-offline.yml"
        site_offline.write_text(yaml.safe_dump([site_play]))
        site_vars = {
            "ansible_become": False,
            "ansible_facts": {
                "os_family": "Debian",
                "distribution": "Ubuntu",
                "distribution_version": "26.04",
                "distribution_major_version": "26",
                "architecture": "x86_64",
                "service_mgr": "systemd",
            },
            "stack_hosts": "all",
            "stack_deploy_asterisk": True,
            "stack_deploy_py_phone_caller": False,
            "stack_deploy_openalert": False,
            "stack_legacy_platform": True,
            "asterisk_install_core_sound_languages": False,
            "asterisk_conf_dir": str(conf_dir),
            "asterisk_sounds_base_dir": str(sounds_base),
            "asterisk_sounds_dir": str(sounds_base / "en"),
            "asterisk_user": str(os.getuid()),
            "asterisk_group": str(os.getgid()),
            "asterisk_managed_partials": ["extensions"],
            "asterisk_dialplan_languages": ["en", "pt_PT", "pt_BR"],
        }
        site_result = self.run_playbook(
            site_offline,
            "--check",
            "--tags", "asterisk_sounds,asterisk_dialplan",
            "-e", json.dumps(site_vars),
        )
        site_output = site_result.stdout + site_result.stderr
        self.assertEqual(site_result.returncode, 0, site_output)
        self.assertIn("Deploy Py-Phone-Caller partial configurations", site_output)
        self.assertIn("Deploy localized custom .wav files per language", site_output)
        for forbidden in (
            "Install System Dependencies and Asterisk",
            "Ensure Asterisk group exists",
            "Ensure Asterisk user exists",
            "Inject Includes into main configuration files",
            "Configure HTTP Server settings",
            "Ensure ARI general configuration is enabled",
            "Ensure Asterisk service is started and enabled",
            "restart asterisk",
        ):
            self.assertNotIn(forbidden, site_output)


if __name__ == "__main__":
    unittest.main()