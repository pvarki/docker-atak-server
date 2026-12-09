"""Run with /usr/bin/python3 -m unittest discover -s /workspace/tests in the TAK image."""

import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import coreconfig  # noqa: E402


class CoreConfigTest(unittest.TestCase):
    """Exercise real template/schema compatibility and persistence across startup."""

    def setUp(self) -> None:
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.folder = Path(self.work.name)
        self.template = self.folder / "template.xml"
        self.environment = dict(
            os.environ,
            TAKSERVER_CERT_PASS="test",
            CA_PASS="test",
            POSTGRES_USER="tak",
            POSTGRES_PASSWORD="new-password",  # pragma: allowlist secret
            POSTGRES_ADDRESS="new-db",
            TAK_SERVER_ADDRESS="tak.test",
        )
        self.environment.pop("LDAP_BIND_PASSWORD", None)
        self.environment.pop("LDAP_UPDATE_INTERVAL", None)
        for name in list(self.environment):
            if name.startswith(("TAK_HTTPS_", "TAK_FEDHUB_")):
                self.environment.pop(name)
        self.render_template()
        self.schema = Path("/opt/tak/CoreConfig.xsd")
        self.destination = self.folder / "CoreConfig_config.xml"

    def render_template(self) -> None:
        template_path = Path(__file__).resolve().parents[1] / "templates/CoreConfig.tpl"
        self.template.write_bytes(
            subprocess.run(
                ["gomplate", "-f", str(template_path)],
                env=self.environment,
                check=True,
                capture_output=True,
            ).stdout
        )

    def save(self, root: etree._Element, destination: Path | None = None) -> None:
        (destination or self.destination).write_bytes(etree.tostring(root))

    def prepare(self, legacy: Path | None = None) -> None:
        coreconfig.prepare(self.template, self.destination, self.schema, legacy)

    def test_preserves_admin_settings_and_updates_deployment(self) -> None:
        saved = coreconfig.read_xml(self.template)
        federation = coreconfig.require(saved, "federation")
        federation.set("allowMissionFederation", "false")
        outgoing = etree.Element(
            f"{{{coreconfig.NS}}}federation-outgoing",
            address="peer.test",
            port="9001",
            displayName="peer",
        )
        federation.insert(1, outgoing)
        peer = etree.Element(
            f"{{{coreconfig.NS}}}federate", id="AB:CD", name="peer", archive="false"
        )
        etree.SubElement(peer, f"{{{coreconfig.NS}}}inboundGroup").text = "team"
        federation.insert(2, peer)
        tls = coreconfig.require(saved, "federation/federation-server/tls")
        tls.set("truststoreFile", "/custom/fed.jks")
        tls.set("truststorePass", "admin-password")
        coreconfig.require(saved, "repository/connection").set(
            "url", "jdbc:postgresql://old-db/cot"
        )
        coreconfig.require(saved, "network").remove(
            coreconfig.require(saved, "network/input[@_name='stdssl-noarchive']")
        )
        extra = etree.Element(
            f"{{{coreconfig.NS}}}input", _name="custom", port="8092", protocol="tls"
        )
        coreconfig.require(saved, "network").insert(1, extra)
        self.save(saved)
        old = self.destination.read_bytes()
        self.prepare()
        result = coreconfig.read_xml(self.destination)
        self.assertEqual(
            coreconfig.require(result, "federation").get("allowMissionFederation"),
            "false",
        )
        self.assertEqual(
            coreconfig.require(result, "federation/federate/inboundGroup").text, "team"
        )
        self.assertEqual(
            coreconfig.require(result, "federation/federation-outgoing").get("address"),
            "peer.test",
        )
        self.assertEqual(
            coreconfig.require(result, "federation/federation-server/tls").get(
                "truststorePass"
            ),
            "admin-password",
        )
        self.assertEqual(
            coreconfig.require(result, "network/input[@_name='stdssl-noarchive']").get(
                "archive"
            ),
            "false",
        )
        self.assertIsNotNone(
            coreconfig.require(result, "network/input[@_name='custom']")
        )
        self.assertIn(
            "new-db", coreconfig.require(result, "repository/connection").get("url", "")
        )
        self.assertEqual(
            self.destination.with_suffix(".xml.pre-merge-backup").read_bytes(), old
        )
        before = self.destination.read_bytes()
        self.prepare()
        self.assertEqual(self.destination.read_bytes(), before)
        self.assertEqual(
            self.destination.with_suffix(".xml.pre-merge-backup").read_bytes(), old
        )

    def test_initialization_and_legacy_migration(self) -> None:
        self.prepare()
        self.assertTrue(self.destination.exists())
        self.assertEqual(self.destination.stat().st_mode & 0o777, 0o600)
        legacy = self.folder / "CoreConfig.xml"
        saved = coreconfig.read_xml(self.template)
        coreconfig.require(saved, "federation").set("allowMissionFederation", "false")
        self.save(saved, legacy)
        # Existing config-service state wins over an older common file.
        self.prepare(legacy)
        self.assertEqual(
            coreconfig.require(coreconfig.read_xml(self.destination), "federation").get(
                "allowMissionFederation"
            ),
            "true",
        )
        self.destination.unlink()
        self.prepare(legacy)
        self.assertEqual(
            coreconfig.require(coreconfig.read_xml(self.destination), "federation").get(
                "allowMissionFederation"
            ),
            "false",
        )

    def test_restores_missing_sections_without_duplicates(self) -> None:
        for path in (
            "federation",
            "federation/federation-server",
            "federation/federation-server/tls",
            "network",
            "repository",
            "security",
            "auth",
        ):
            with self.subTest(path=path):
                saved = coreconfig.read_xml(self.template)
                parent_path = path.rpartition("/")[0]
                parent = (
                    coreconfig.require(saved, parent_path) if parent_path else saved
                )
                parent.remove(coreconfig.require(saved, path))
                logging = coreconfig.require(saved, "logging")
                logging.set("auditLoggingEnabled", "false")
                self.save(saved)
                before = self.destination.read_bytes()

                self.prepare()
                result = coreconfig.read_xml(self.destination)
                for managed_path in coreconfig.MANAGED:
                    self.assertEqual(len(coreconfig.select(result, managed_path)), 1)
                self.assertEqual(
                    etree.tostring(coreconfig.require(result, "logging")),
                    etree.tostring(logging),
                )
                backup = self.destination.with_suffix(".xml.pre-merge-backup")
                self.assertEqual(backup.read_bytes(), before)

                restored = self.destination.read_bytes()
                self.prepare()
                self.assertEqual(self.destination.read_bytes(), restored)
                self.assertEqual(backup.read_bytes(), before)

    def test_ambiguous_saved_elements_are_not_replaced(self) -> None:
        for path in (
            "federation/federation-server",
            "network/input[@_name='stdssl']",
            "repository/connection",
            "security/tls",
        ):
            with self.subTest(path=path):
                saved = coreconfig.read_xml(self.template)
                parent = coreconfig.require(saved, path.rpartition("/")[0])
                parent.append(deepcopy(coreconfig.require(saved, path)))
                self.save(saved)
                before = self.destination.read_bytes()

                with self.assertRaisesRegex(
                    ValueError, "Multiple configuration elements match"
                ):
                    self.prepare()
                self.assertEqual(self.destination.read_bytes(), before)
                self.assertFalse(
                    self.destination.with_suffix(".xml.pre-merge-backup").exists()
                )

    def test_invalid_saved_xml_is_not_replaced(self) -> None:
        for contents in (
            b"broken XML",
            b'<Configuration xmlns="http://bbn.com/marti/xml/config"><invalid/></Configuration>',
        ):
            self.destination.write_bytes(contents)
            with self.assertRaises((ValueError, etree.LxmlError)):
                self.prepare()
            self.assertEqual(self.destination.read_bytes(), contents)
            self.assertFalse(
                self.destination.with_suffix(".xml.pre-merge-backup").exists()
            )

    def test_conflicting_admin_port_is_not_overwritten(self) -> None:
        saved = coreconfig.read_xml(self.template)
        listener = coreconfig.require(saved, "network/input[@_name='stdssl-noarchive']")
        listener.set("_name", "admin-listener")
        self.save(saved)
        before = self.destination.read_bytes()
        with self.assertRaisesRegex(ValueError, "Duplicate tcp listener on port 8090"):
            self.prepare()
        self.assertEqual(self.destination.read_bytes(), before)

    def test_ldap_can_be_enabled_and_disabled(self) -> None:
        self.prepare()
        self.environment["LDAP_BIND_PASSWORD"] = "test"  # pragma: allowlist secret
        self.environment["LDAP_URL"] = "ldap://directory.test"
        self.render_template()
        self.prepare()
        enabled = coreconfig.read_xml(self.destination)
        self.assertEqual(
            coreconfig.require(enabled, "auth/ldap").get("url"), "ldap://directory.test"
        )
        self.assertEqual(
            coreconfig.require(enabled, "auth/ldap").get("updateinterval"), "6000"
        )
        self.environment["LDAP_UPDATE_INTERVAL"] = "12000"
        self.render_template()
        self.prepare()
        configured = coreconfig.read_xml(self.destination)
        self.assertEqual(
            coreconfig.require(configured, "auth/ldap").get("updateinterval"), "12000"
        )
        # Fresh RASENMAEHER startup must also validate the actual LDAP template.
        self.destination.unlink()
        self.prepare()
        self.environment.pop("LDAP_BIND_PASSWORD")
        self.render_template()
        self.prepare()
        disabled = coreconfig.read_xml(self.destination)
        self.assertIsNone(coreconfig.one(disabled, "auth/ldap"))
        self.assertIsNone(coreconfig.require(disabled, "auth").get("default"))

    def test_additional_cot_listener_does_not_change_https_identity(self) -> None:
        config = coreconfig.read_xml(self.template)
        self.assertEqual(
            coreconfig.require(config, "network/connector[@_name='https']").get(
                "keystoreFile"
            ),
            "/opt/tak/data/certs/files/takserver-https.jks",
        )
        self.assertEqual(
            coreconfig.require(config, "security/tls").get("keystoreFile"),
            "/opt/tak/data/certs/files/takserver.jks",
        )
        for name, port in (("stdssl", "8089"), ("stdssl-noarchive", "8090")):
            listener = coreconfig.require(config, f"network/input[@_name='{name}']")
            self.assertEqual(listener.get("port"), port)
            self.assertEqual(listener.get("protocol"), "tls")

    def test_hub_connection_only_from_first_start(self) -> None:
        fingerprint = ":".join(["AB"] * 32)
        self.assertEqual(
            coreconfig.select(
                coreconfig.read_xml(self.template), "federation/federateCA"
            ),
            [],
        )
        self.environment["TAK_FEDHUB_ADDRESS"] = "fedhub.mother.test"
        self.environment["TAK_FEDHUB_CA_FINGERPRINT"] = fingerprint
        self.render_template()
        self.prepare()
        config = coreconfig.read_xml(self.destination)
        outgoing = coreconfig.select(config, "federation/federation-outgoing")
        self.assertEqual(
            [
                (
                    o.get("displayName"),
                    o.get("address"),
                    o.get("port"),
                    o.get("protocolVersion"),
                )
                for o in outgoing
            ],
            [("fedhub", "fedhub.mother.test", "9102", "2")],
        )
        self.assertEqual(outgoing[0].get("reconnectInterval"), "30")
        ca = coreconfig.select(config, "federation/federateCA")
        self.assertEqual([c.get("fingerprint") for c in ca], [fingerprint])
        self.assertEqual([g.text for g in ca[0]], ["default", "default"])
        # Saved federation settings win: later variable changes or removal do not touch them.
        self.environment["TAK_FEDHUB_ADDRESS"] = "fedhub.other.test"
        self.environment["TAK_FEDHUB_RECONNECT_INTERVAL"] = "5"
        self.render_template()
        self.prepare()
        for name in (
            "TAK_FEDHUB_ADDRESS",
            "TAK_FEDHUB_CA_FINGERPRINT",
            "TAK_FEDHUB_RECONNECT_INTERVAL",
        ):
            self.environment.pop(name)
        self.render_template()
        self.prepare()
        kept = coreconfig.read_xml(self.destination)
        self.assertEqual(
            [
                o.get("address")
                for o in coreconfig.select(kept, "federation/federation-outgoing")
            ],
            ["fedhub.mother.test"],
        )
        self.assertEqual(len(coreconfig.select(kept, "federation/federateCA")), 1)


if __name__ == "__main__":
    unittest.main()
