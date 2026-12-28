# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Service Configurator Module
===========================

Configures AutoBot services to use TLS certificates.
Updates service configurations on VMs and local services.

Services configured:
- Redis Stack (TLS connections)
- Backend FastAPI (HTTPS)
- Inter-service communication
"""

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Dict

import asyncssh

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config as ssot_config
from pki.config import REDIS_STACK_CONFIG_PATH, VM_DEFINITIONS, TLSConfig

logger = get_logger(__name__)


@dataclass
class ConfigurationResult:
    """Result of service configuration."""

    service_name: str
    vm_name: str
    success: bool
    message: str
    restart_required: bool = False


def _build_redis_tls_config(
    remote_cert_dir: str,
    auth_clients: str = "optional",
    disable_plain_port: bool = False,
) -> str:
    """
    Build Redis TLS configuration snippet.

    Issue #665: Extracted from configure_redis_tls to reduce function length.
    Issue #725: Added auth_clients and disable_plain_port parameters for mTLS migration.

    Args:
        remote_cert_dir: Remote directory path for certificates
        auth_clients: Client authentication mode:
            - "optional": Clients may use certificates (dual-auth mode for migration)
            - "yes": Clients MUST use certificates (full mTLS enforcement)
            - "no": Client certificates not required
        disable_plain_port: If True, sets port 0 to disable non-TLS connections

    Returns:
        Redis TLS configuration string
    """
    plain_port = 0 if disable_plain_port else ssot_config.port.redis
    # The plain port stands above the block's first line, so removing the block (mtls-migrate's rollback) keeps it.
    return f"""
port {plain_port}
# TLS Configuration (AutoBot PKI)
tls-port {ssot_config.tls.redis_tls_port}
tls-cert-file {remote_cert_dir}/server-cert.pem
tls-key-file {remote_cert_dir}/server-key.pem
tls-ca-cert-file {remote_cert_dir}/ca-cert.pem
tls-auth-clients {auth_clients}
"""


def _append_replacing_port(snippet: str, config_path: str) -> str:
    """Shell command that adds ``snippet`` to the config and drops the port lines it had.

    A second port line would stop mtls-migrate's cutover (#23851). ``sed`` reports no error when it cannot read
    the snippet or the config is empty, so the edit is made on a copy, which replaces the config only when it
    holds the snippet's port lines. The copy is named after the snippet, whose name is one run's own.
    """
    edited = f"{config_path}.{PurePosixPath(snippet).name}"
    edit = f"sed -i -E -e '$r {snippet}' -e '/^[[:space:]]*port[[:space:]]/Id' {edited}"
    holds = f"sudo grep -qE '^port [0-9]+$' {edited} && sudo grep -qE '^tls-port [0-9]+$' {edited}"
    replace = f"sudo cp -p {config_path} {edited} && sudo {edit} && {holds} && sudo mv {edited} {config_path}"
    return f"{{ {replace}; }} || {{ sudo rm -f {edited}; false; }}"


async def _write_tls_config_to_redis(conn, tls_config: str) -> None:
    """
    Write TLS configuration to Redis config file via SFTP.

    Issue #665: Extracted from configure_redis_tls to reduce function length.

    Args:
        conn: AsyncSSH connection
        tls_config: TLS configuration content to write
    """
    # A name of its own per call: two runs that shared one could remove it under each other.
    temp_config = (await conn.run("mktemp", check=True)).stdout.strip()
    # #17434 corrects the citation this line used to carry. It read "(Issue #725:
    # Use correct Redis Stack config path)" over /etc/redis-stack/redis-stack.conf,
    # and #725 names /etc/redis-stack.conf -- once, in its body, and never the
    # other spelling. The comment cited a ruling that says the opposite, so the
    # TLS block was appended to a path whose directory does not exist and the
    # append silently reached nothing.
    try:
        async with conn.start_sftp_client() as sftp:
            async with sftp.open(temp_config, "w", encoding="utf-8") as f:
                await f.write(tls_config)
        await conn.run(_append_replacing_port(temp_config, REDIS_STACK_CONFIG_PATH), check=True)
    finally:
        await conn.run(f"rm -f {temp_config}")


async def _check_redis_service_status(conn) -> ConfigurationResult | None:
    """
    Check if Redis Stack service is running.

    Issue #620: Extracted from configure_redis_tls to reduce function length.

    Args:
        conn: AsyncSSH connection

    Returns:
        ConfigurationResult with failure if Redis not running, None if running OK.
    """
    status_result = await conn.run(
        "systemctl is-active redis-stack-server",
    )
    if status_result.returncode != 0:
        return ConfigurationResult(
            service_name="redis-stack-server",
            vm_name="redis",
            success=False,
            message="Redis Stack is not running",
        )
    return None


def _create_redis_error_result(error: Exception, is_ssh_error: bool = False) -> ConfigurationResult:
    """
    Create an error ConfigurationResult for Redis TLS configuration.

    Issue #620.

    Args:
        error: The exception that occurred
        is_ssh_error: Whether this is an SSH-specific error

    Returns:
        ConfigurationResult with failure status and error message
    """
    message = f"SSH error: {error}" if is_ssh_error else str(error)
    return ConfigurationResult(
        service_name="redis-stack-server",
        vm_name="redis",
        success=False,
        message=message,
    )


async def _apply_redis_tls_config(
    conn,
    remote_cert_dir: str,
    auth_clients: str,
    disable_plain_port: bool,
) -> ConfigurationResult:
    """
    Check for existing TLS config and apply if needed.

    Issue #620: Extracted from configure_redis_tls to reduce function length.

    Args:
        conn: AsyncSSH connection
        remote_cert_dir: Remote directory path for certificates
        auth_clients: Client authentication mode
        disable_plain_port: If True, disables non-TLS port

    Returns:
        ConfigurationResult indicating success/failure and if restart needed.
    """
    # #17434: same corrected path as the append above. Against the old spelling
    # this grep always missed, so the configurator re-applied the TLS block on
    # every run and never reported it as already present.
    check_result = await conn.run(f"grep -q 'tls-port' {REDIS_STACK_CONFIG_PATH} 2>/dev/null || echo 'not_found'")

    if "not_found" in check_result.stdout:
        # Issue #665: Uses extracted helpers
        # Issue #725: Pass auth_clients and disable_plain_port
        tls_config = _build_redis_tls_config(
            remote_cert_dir,
            auth_clients=auth_clients,
            disable_plain_port=disable_plain_port,
        )
        await _write_tls_config_to_redis(conn, tls_config)

        logger.info("Redis TLS configuration added")
        return ConfigurationResult(
            service_name="redis-stack-server",
            vm_name="redis",
            success=True,
            message="TLS configuration added. Redis restart required.",
            restart_required=True,
        )

    logger.info("Redis TLS already configured")
    return ConfigurationResult(
        service_name="redis-stack-server",
        vm_name="redis",
        success=True,
        message="TLS already configured",
        restart_required=False,
    )


class ServiceConfigurator:
    """
    Configures services to use TLS certificates.

    Handles:
    - Redis TLS configuration
    - Service restart coordination
    - Configuration file updates
    """

    def __init__(self, config: TLSConfig | None = None):
        """Initialize configurator."""
        self.config = config or TLSConfig()

    async def configure_all(self) -> Dict[str, ConfigurationResult]:
        """Configure all services for TLS."""
        results = {}

        # Configure Redis TLS
        redis_result = await self.configure_redis_tls()
        results["redis"] = redis_result

        return results

    async def configure_redis_tls(
        self,
        auth_clients: str = "optional",
        disable_plain_port: bool = False,
    ) -> ConfigurationResult:
        """
        Configure Redis Stack for TLS connections.

        Issue #620: Uses extracted helpers for config, SFTP, and error handling.

        Args:
            auth_clients: Client authentication mode ("optional", "yes", "no")
            disable_plain_port: If True, disables non-TLS port (port 0)
        """
        from autobot_shared.ssot_config import config

        vm_ip = VM_DEFINITIONS.get("redis", config.vm.redis)
        logger.info("Configuring Redis Stack for TLS")

        try:
            async with asyncssh.connect(
                vm_ip,
                username=self.config.ssh_user,
                client_keys=[str(self.config.ssh_key_path)],
                connect_timeout=10,
            ) as conn:
                # Issue #620: Use extracted helper for service status check
                status_error = await _check_redis_service_status(conn)
                if status_error:
                    return status_error

                # Issue #620: Use extracted helper for TLS config application
                return await _apply_redis_tls_config(
                    conn,
                    self.config.remote_cert_dir,
                    auth_clients,
                    disable_plain_port,
                )

        except asyncssh.Error as e:
            logger.error("SSH error configuring Redis: %s", e)
            return _create_redis_error_result(e, is_ssh_error=True)
        except Exception as e:
            logger.error("Error configuring Redis: %s", e)
            return _create_redis_error_result(e)

    async def restart_service(self, vm_name: str, service_name: str) -> bool:
        """Restart a service on a VM."""
        vm_ip = VM_DEFINITIONS.get(vm_name)
        if not vm_ip:
            logger.error(f"Unknown VM: {vm_name}")
            return False

        try:
            async with asyncssh.connect(
                vm_ip,
                username=self.config.ssh_user,
                client_keys=[str(self.config.ssh_key_path)],
                connect_timeout=10,
            ) as conn:
                result = await conn.run(
                    f"sudo systemctl restart {service_name}",
                )

                if result.returncode == 0:
                    logger.info(f"Restarted {service_name} on {vm_name}")
                    return True
                else:
                    logger.error(f"Failed to restart {service_name}: {result.stderr}")
                    return False

        except Exception as e:
            logger.error(f"Error restarting {service_name} on {vm_name}: {e}")
            return False

    def generate_backend_tls_config(self) -> str:
        """Generate TLS configuration snippet for FastAPI backend."""
        cert_dir = self.config.cert_dir_path / "main-host"

        return f"""
# TLS Configuration for FastAPI (uvicorn)
# Add these to your uvicorn.run() call:
#
# import ssl
# ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
# ssl_context.load_cert_chain(
#     certfile="{cert_dir}/server-cert.pem",
#     keyfile="{cert_dir}/server-key.pem",
# )
#
# uvicorn.run(
#     app,
#     host="0.0.0.0",
#     port=8001,
#     ssl_keyfile="{cert_dir}/server-key.pem",
#     ssl_certfile="{cert_dir}/server-cert.pem",
# )
"""

    def get_tls_context_params(self) -> dict:
        """Get parameters for creating SSL context."""
        cert_dir = self.config.cert_dir_path / "main-host"
        return {
            "ca_certs": str(self.config.ca_cert_path),
            "certfile": str(cert_dir / "server-cert.pem"),
            "keyfile": str(cert_dir / "server-key.pem"),
        }

    async def enable_dual_auth(self) -> ConfigurationResult:
        """
        Enable TLS with optional client authentication (migration phase).

        Issue #725: This is phase 1 of mTLS migration - allows both
        password and certificate authentication.
        """
        logger.info("Enabling Redis TLS with dual authentication (optional)")
        return await self.configure_redis_tls(
            auth_clients="optional",
            disable_plain_port=False,
        )

    async def enforce_mtls(self) -> ConfigurationResult:
        """
        Enforce full mTLS - require client certificates and disable plain port.

        Issue #725: This is the final phase of mTLS migration - enforces
        certificate-based authentication and disables non-TLS connections.

        WARNING: Ensure all clients have valid certificates before calling this.
        """
        logger.info("Enforcing mTLS: requiring client certificates, disabling plain port")
        return await self.configure_redis_tls(
            auth_clients="yes",
            disable_plain_port=True,
        )
