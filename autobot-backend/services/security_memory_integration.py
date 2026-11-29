# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Security Assessment Memory Integration

Integrates security assessment findings with Memory MCP for:
- Entity creation from scan results (hosts, services, vulnerabilities)
- Relationship tracking (host → service → vulnerability)
- Semantic search over security findings
- Graph-RAG queries for security context

Issue: #260
"""

from dataclasses import dataclass
from typing import Any, FrozenSet

from autobot_memory_graph import RELATION_TYPES, AutoBotMemoryGraph, canonical_relation_type
from autobot_shared.logging_manager import get_logger
from knowledge.where_combine import and_where
from services.security_memory_scope import PlatformGraphAccess

# Issue #380: Module-level frozenset for security-related tags
_SECURITY_TAGS: FrozenSet[str] = frozenset({"security", "vulnerability", "host", "service"})


@dataclass
class VulnerabilityRequest:
    """
    Request parameters for creating a vulnerability entity.

    Issue #319: Reduces long parameter list in create_vulnerability_entity().
    Groups vulnerability data into a single request object.
    """

    assessment_id: str
    host_ip: str
    cve_id: str | None = None
    title: str = ""
    severity: str = "unknown"
    description: str = ""
    affected_port: int | None = None
    affected_service: str | None = None
    references: list[str] | None = None
    metadata: dict[str, Any] | None = None


@dataclass
class ServiceRequest:
    """
    Request parameters for creating a service entity.

    Issue #319: Reduces long parameter list in create_service_entity().
    Groups service data into a single request object.
    """

    assessment_id: str
    host_ip: str
    port: int
    protocol: str = "tcp"
    service_name: str | None = None
    version: str | None = None
    product: str | None = None
    metadata: dict[str, Any] | None = None


logger = get_logger(__name__)

# Issue #13452: one explicit table instead of two membership sets whose targets
# were implied by an if/elif chain. Every security-domain relation name maps to
# a canonical autobot_memory_graph relation here; create_relation() rejects
# anything else, and _create_security_relation() swallows the ValueError, so an
# unmapped name means a silently dropped edge (#13367). The assertion below
# makes drift an import-time failure rather than a missing graph edge.
SECURITY_TO_BASE_RELATION: dict[str, str] = {
    "contains": "contains",
    "runs": "contains",  # host contains the service it runs
    "has_vulnerability": "contains",  # service contains the finding
    "exploited_by": "contains",
    "affects": "related_to",  # vulnerability ←→ affected host/service
    "related_to": "related_to",
    "depends_on": "depends_on",
}


# Security-specific entity types (extend base ENTITY_TYPES)
SECURITY_ENTITY_TYPES = {
    "security_assessment": "Root assessment entity",
    "target_network": "Network/CIDR being assessed",
    "target_host": "Individual host IP",
    "service": "Service running on a port",
    "vulnerability": "Identified vulnerability/CVE",
    "exploit_attempt": "Exploitation attempt (training mode)",
    "finding": "General security finding",
}

# Security-specific relation types (documentation for SECURITY_TO_BASE_RELATION)
SECURITY_RELATION_TYPES = {
    "contains": "Parent contains child (assessment → network → host)",
    "runs": "Host runs service",
    "has_vulnerability": "Service has vulnerability",
    "exploited_by": "Vulnerability exploited by attempt",
    "related_to": "General cross-reference",
    "depends_on": "Dependency relationship",
    "affects": "Vulnerability affects service/host",
}


def verify_security_relation_vocabulary() -> None:
    """Raise if the security vocabulary has drifted from the canonical one.

    Deliberately NOT called at import: the drift it detects is static, so a
    failure here would only ever turn a source-level mistake into a backend
    startup failure. relation_vocabulary_test.py calls it instead, which
    catches the same drift at the point it is introduced.

    Raises:
        RuntimeError: If the two security tables disagree, or if any mapped
            target is not a canonical autobot_memory_graph relation type.
    """
    if set(SECURITY_RELATION_TYPES) != set(SECURITY_TO_BASE_RELATION):
        raise RuntimeError(
            "security relation tables disagree: "
            f"{sorted(set(SECURITY_RELATION_TYPES) ^ set(SECURITY_TO_BASE_RELATION))}"
        )
    unmapped = set(SECURITY_TO_BASE_RELATION.values()) - RELATION_TYPES
    if unmapped:
        raise RuntimeError(f"security relations map onto non-canonical types: {sorted(unmapped)}")


class SecurityFindingsIndex:
    """ChromaDB index for semantic search over security findings."""

    COLLECTION_NAME = "security_findings"

    def __init__(self) -> None:
        self._collection = None
        self._initialized = False

    async def initialize(self) -> None:
        """Initialize ChromaDB collection."""
        if self._initialized:
            return
        from knowledge.backends import get_async_default_client

        client = await get_async_default_client(db_path="data/chromadb")
        self._collection = await client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            metadata={"description": "Security assessment findings"},
        )
        self._initialized = True

    async def index_finding(self, finding_id, text, metadata) -> None:
        """Index a finding for semantic search."""
        await self.initialize()
        await self._collection.upsert(ids=[finding_id], documents=[text], metadatas=[metadata])

    async def search_findings(self, query, n_results=10, where=None):
        """Search findings by semantic similarity."""
        await self.initialize()
        kwargs = {"query_texts": [query], "n_results": n_results}
        if where:
            kwargs["where"] = where
        results = await self._collection.query(**kwargs)
        return results


class SecurityMemoryIntegration(PlatformGraphAccess):
    """
    Integrates security assessment data with Memory MCP.

    Creates structured entities and relationships from security findings
    to enable Graph-RAG queries and persistent knowledge storage.

    Usage:
        integration = SecurityMemoryIntegration()
        await integration.initialize()

        # Store assessment as entity
        await integration.create_assessment_entity(assessment)

        # Store host with relationships
        await integration.create_host_entity(assessment_id, host_data)

        # Query findings
        results = await integration.search_security_findings("SSH vulnerability")
    """

    def __init__(self, memory_graph: AutoBotMemoryGraph | None = None) -> None:
        """
        Initialize security memory integration.

        Args:
            memory_graph: Optional existing memory graph instance
        """
        self._memory_graph = memory_graph
        self._findings_index = SecurityFindingsIndex()
        self._initialized = False

    async def initialize(self) -> None:
        """Initialize the memory graph connection."""
        if self._initialized:
            return

        if self._memory_graph is None:
            self._memory_graph = AutoBotMemoryGraph()

        await self._memory_graph.initialize()
        self._initialized = True
        logger.info("SecurityMemoryIntegration initialized")

    async def ensure_initialized(self) -> None:
        """Ensure the integration is initialized."""
        if not self._initialized:
            await self.initialize()

    def _build_assessment_observations(
        self,
        name: str,
        target: str,
        scope: list[str],
        training_mode: bool,
        metadata: dict[str, Any] | None,
    ) -> list[str]:
        """
        Build observations list for a security assessment entity.

        Issue #620.
        """
        observations = [
            f"Security assessment: {name}",
            f"Primary target: {target}",
            f"Scope: {', '.join(scope)}",
            f"Training mode: {'enabled' if training_mode else 'disabled'}",
        ]
        if metadata:
            for key, value in metadata.items():
                observations.append(f"{key}: {value}")
        return observations

    async def _store_assessment_in_memory(
        self,
        assessment_id: str,
        name: str,
        target: str,
        scope: list[str],
        training_mode: bool,
        observations: list[str],
        metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """
        Store assessment entity in memory graph.

        Issue #620.
        """
        return await self._create_platform_entity(
            entity_type="task",
            name=f"Security Assessment: {name}",
            observations=observations,
            metadata={
                "assessment_id": assessment_id,
                "type": "security_assessment",
                "target": target,
                "scope": scope,
                "training_mode": training_mode,
                **(metadata or {}),
            },
            tags=["security", "assessment", "pentest"],
        )

    async def create_assessment_entity(
        self,
        assessment_id: str,
        name: str,
        target: str,
        scope: list[str],
        training_mode: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Create a memory entity for a security assessment.

        Args:
            assessment_id: Unique assessment identifier
            name: Assessment name
            target: Primary target
            scope: In-scope targets
            training_mode: Whether exploitation is enabled
            metadata: Additional metadata

        Returns:
            Created entity data
        """
        await self.ensure_initialized()
        observations = self._build_assessment_observations(name, target, scope, training_mode, metadata)
        entity = await self._store_assessment_in_memory(
            assessment_id, name, target, scope, training_mode, observations, metadata
        )
        logger.info("Created assessment entity: %s", assessment_id)
        return entity

    def _build_host_observations(
        self,
        ip: str,
        status: str,
        hostname: str | None,
        os_guess: str | None,
        metadata: dict[str, Any] | None,
    ) -> list[str]:
        """
        Build observations list for a host entity.

        Issue #620.
        """
        observations = [f"Target host: {ip}", f"Status: {status}"]
        if hostname:
            observations.append(f"Hostname: {hostname}")
        if os_guess:
            observations.append(f"OS: {os_guess}")
        if metadata:
            if metadata.get("mac_address"):
                observations.append(f"MAC: {metadata['mac_address']}")
            if metadata.get("vendor"):
                observations.append(f"Vendor: {metadata['vendor']}")
        return observations

    async def _store_host_in_memory(
        self,
        ip: str,
        observations: list[str],
        assessment_id: str,
        hostname: str | None,
        status: str,
        os_guess: str | None,
        metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """
        Store host entity in memory graph.

        Issue #620.
        """
        return await self._create_platform_entity(
            entity_type="context",
            name=f"Host: {ip}",
            observations=observations,
            metadata={
                "assessment_id": assessment_id,
                "type": "target_host",
                "ip": ip,
                "hostname": hostname,
                "status": status,
                "os_guess": os_guess,
                **(metadata or {}),
            },
            tags=["security", "host", "target"],
        )

    async def create_host_entity(
        self,
        assessment_id: str,
        ip: str,
        hostname: str | None = None,
        status: str = "up",
        os_guess: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Create a memory entity for a discovered host.

        Args:
            assessment_id: Parent assessment ID
            ip: Host IP address
            hostname: Optional hostname
            status: Host status (up/down)
            os_guess: OS detection result
            metadata: Additional metadata

        Returns:
            Created entity data
        """
        await self.ensure_initialized()
        observations = self._build_host_observations(ip, status, hostname, os_guess, metadata)
        entity = await self._store_host_in_memory(ip, observations, assessment_id, hostname, status, os_guess, metadata)
        await self._create_security_relation(
            from_entity=f"Security Assessment: {assessment_id}",
            to_entity=f"Host: {ip}",
            relation_type="contains",
        )
        await self._index_host_finding(assessment_id, ip, hostname, status, os_guess, metadata)
        logger.info("Created host entity: %s for assessment %s", ip, assessment_id)
        return entity

    def _build_service_observations(
        self,
        host_ip: str,
        port: int,
        protocol: str,
        service_name: str | None,
        version: str | None,
        product: str | None,
    ) -> list[str]:
        """
        Build observations list for a service entity.

        Issue #620.
        """
        observations = [
            f"Service on {host_ip}:{port}/{protocol}",
            f"Service: {service_name or 'unknown'}",
        ]
        if version:
            observations.append(f"Version: {version}")
        if product:
            observations.append(f"Product: {product}")
        return observations

    async def _store_service_in_memory(
        self,
        entity_name: str,
        observations: list[str],
        assessment_id: str,
        host_ip: str,
        port: int,
        protocol: str,
        service_name: str | None,
        version: str | None,
        product: str | None,
        metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """
        Store service entity in memory graph.

        Issue #620.
        """
        return await self._create_platform_entity(
            entity_type="context",
            name=entity_name,
            observations=observations,
            metadata={
                "assessment_id": assessment_id,
                "type": "service",
                "host_ip": host_ip,
                "port": port,
                "protocol": protocol,
                "service_name": service_name,
                "version": version,
                "product": product,
                **(metadata or {}),
            },
            tags=["security", "service", service_name or "unknown"],
        )

    async def create_service_entity(
        self,
        assessment_id: str,
        host_ip: str,
        port: int,
        protocol: str = "tcp",
        service_name: str | None = None,
        version: str | None = None,
        product: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Create a memory entity for a discovered service.

        Args:
            assessment_id: Parent assessment ID
            host_ip: Host IP address
            port: Port number
            protocol: Protocol (tcp/udp)
            service_name: Service name
            version: Service version
            product: Product name
            metadata: Additional metadata

        Returns:
            Created entity data
        """
        await self.ensure_initialized()
        service_desc = service_name or "unknown"
        entity_name = f"Service: {host_ip}:{port}/{protocol} ({service_desc})"
        observations = self._build_service_observations(host_ip, port, protocol, service_name, version, product)
        entity = await self._store_service_in_memory(
            entity_name,
            observations,
            assessment_id,
            host_ip,
            port,
            protocol,
            service_name,
            version,
            product,
            metadata,
        )
        await self._create_security_relation(
            from_entity=f"Host: {host_ip}",
            to_entity=entity_name,
            relation_type="runs",
        )
        await self._index_service_finding(assessment_id, host_ip, port, protocol, service_name, version, product)
        logger.info("Created service entity: %s", entity_name)
        return entity

    def _build_vuln_observations(
        self,
        vuln_name: str,
        severity: str,
        host_ip: str,
        description: str,
        affected_port: int | None,
        affected_service: str | None,
        references: list[str] | None,
    ) -> list[str]:
        """Build observations list for vulnerability (Issue #281 - extracted helper)."""
        observations = [
            f"Vulnerability: {vuln_name}",
            f"Severity: {severity.upper()}",
            f"Affected host: {host_ip}",
        ]
        if description:
            observations.append(f"Description: {description}")
        if affected_port:
            observations.append(f"Affected port: {affected_port}")
        if affected_service:
            observations.append(f"Affected service: {affected_service}")
        if references:
            observations.append(f"References: {', '.join(references[:3])}")
        return observations

    async def _create_vuln_relations(
        self,
        host_ip: str,
        entity_name: str,
        affected_port: int | None,
        affected_service: str | None,
    ) -> None:
        """Create relations for vulnerability entity (Issue #281 - extracted helper)."""
        await self._create_security_relation(
            from_entity=f"Host: {host_ip}",
            to_entity=entity_name,
            relation_type="affects",
        )
        if affected_port and affected_service:
            service_entity = f"Service: {host_ip}:{affected_port}/tcp ({affected_service})"
            await self._create_security_relation(
                from_entity=service_entity,
                to_entity=entity_name,
                relation_type="affects",
            )

    async def _store_vulnerability_in_memory(
        self,
        entity_name: str,
        observations: list[str],
        assessment_id: str,
        host_ip: str,
        cve_id: str | None,
        title: str,
        severity: str,
        affected_port: int | None,
        affected_service: str | None,
        metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """
        Store vulnerability entity in memory graph.

        Issue #665: Extracted from create_vulnerability_entity to reduce function length.
        Handles the actual memory graph entity creation with all metadata.

        Args:
            entity_name: Name for the vulnerability entity.
            observations: List of observation strings for the entity.
            assessment_id: Parent assessment ID.
            host_ip: Affected host IP address.
            cve_id: CVE identifier if available.
            title: Vulnerability title.
            severity: Severity level (critical/high/medium/low/info).
            affected_port: Affected port number if applicable.
            affected_service: Affected service name if applicable.
            metadata: Additional metadata dictionary.

        Returns:
            dict[str, Any]: Created entity data from memory graph.
        """
        return await self._create_platform_entity(
            entity_type="bug_fix",
            name=entity_name,
            observations=observations,
            metadata={
                "assessment_id": assessment_id,
                "type": "vulnerability",
                "host_ip": host_ip,
                "cve_id": cve_id,
                "title": title,
                "severity": severity,
                "affected_port": affected_port,
                "affected_service": affected_service,
                **(metadata or {}),
            },
            tags=["security", "vulnerability", severity, cve_id or "no-cve"],
        )

    def _normalize_to_request(
        self,
        request: VulnerabilityRequest | None,
        assessment_id: str | None,
        host_ip: str | None,
        cve_id: str | None,
        title: str,
        severity: str,
        description: str,
        affected_port: int | None,
        affected_service: str | None,
        references: list[str] | None,
        metadata: dict[str, Any] | None,
    ) -> VulnerabilityRequest:
        """
        Normalize parameters into a VulnerabilityRequest object. Issue #620.
        """
        if request is not None:
            return request
        if assessment_id is None or host_ip is None:
            raise ValueError("Either 'request' object or 'assessment_id' and 'host_ip' required")
        return VulnerabilityRequest(
            assessment_id=assessment_id,
            host_ip=host_ip,
            cve_id=cve_id,
            title=title,
            severity=severity,
            description=description,
            affected_port=affected_port,
            affected_service=affected_service,
            references=references,
            metadata=metadata,
        )

    async def _build_and_store_vulnerability(self, req: VulnerabilityRequest) -> dict[str, Any]:
        """
        Build observations, store entity, and create relations. Issue #620.
        """
        vuln_name = req.cve_id or req.title or "Unknown Vulnerability"
        entity_name = f"Vuln: {vuln_name} on {req.host_ip}"
        observations = self._build_vuln_observations(
            vuln_name,
            req.severity,
            req.host_ip,
            req.description,
            req.affected_port,
            req.affected_service,
            req.references,
        )
        entity = await self._store_vulnerability_in_memory(
            entity_name,
            observations,
            req.assessment_id,
            req.host_ip,
            req.cve_id,
            req.title,
            req.severity,
            req.affected_port,
            req.affected_service,
            req.metadata,
        )
        await self._create_vuln_relations(req.host_ip, entity_name, req.affected_port, req.affected_service)
        await self._index_vulnerability_finding(
            req.assessment_id,
            req.host_ip,
            vuln_name,
            req.severity,
            req.description,
            req.affected_port,
            req.affected_service,
        )
        logger.info("Created vulnerability entity: %s", entity_name)
        return entity

    async def create_vulnerability_entity(
        self,
        request: VulnerabilityRequest | None = None,
        *,
        assessment_id: str | None = None,
        host_ip: str | None = None,
        cve_id: str | None = None,
        title: str = "",
        severity: str = "unknown",
        description: str = "",
        affected_port: int | None = None,
        affected_service: str | None = None,
        references: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Create a memory entity for a discovered vulnerability.

        Args:
            request: VulnerabilityRequest object (preferred).
            assessment_id: Parent assessment ID. host_ip: Affected host IP.
            cve_id: CVE ID. title: Title. severity: Level. description: Details.
            affected_port: Port. affected_service: Service. references: URLs.
            metadata: Additional metadata dict.

        Returns:
            dict[str, Any]: Created entity data.
        """
        req = self._normalize_to_request(
            request,
            assessment_id,
            host_ip,
            cve_id,
            title,
            severity,
            description,
            affected_port,
            affected_service,
            references,
            metadata,
        )
        await self.ensure_initialized()
        return await self._build_and_store_vulnerability(req)

    async def _create_security_relation(
        self,
        from_entity: str,
        to_entity: str,
        relation_type: str,
        strength: float = 1.0,
    ) -> bool:
        """
        Create a relationship between security entities.

        Args:
            from_entity: Source entity name
            to_entity: Target entity name
            relation_type: Type of relationship
            strength: Relationship strength (0.0-1.0)

        Returns:
            True if created successfully
        """
        try:
            # Map security relation names onto the canonical vocabulary
            # (autobot_memory_graph.core.RELATION_TYPES) — create_relation
            # rejects anything outside it and the except below swallows the
            # ValueError, so an unmapped name is a silently dropped edge
            # (#13367, #13452).
            base_relation = SECURITY_TO_BASE_RELATION.get(relation_type, canonical_relation_type(relation_type))

            await self._memory_graph.create_relation(
                from_entity=from_entity,
                to_entity=to_entity,
                relation_type=base_relation,
                strength=strength,
            )
            return True
        except Exception as e:
            logger.warning("Failed to create relation %s -> %s: %s", from_entity, to_entity, e)
            return False

    async def search_security_findings(
        self,
        query: str,
        entity_type: str | None = None,
        severity: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """
        Search for security findings in memory.

        Args:
            query: Search query
            entity_type: Filter by type (vulnerability, service, host)
            severity: Filter by severity
            limit: Maximum results

        Returns:
            List of matching entities
        """
        await self.ensure_initialized()

        # Build search query with filters
        search_query = query
        if severity:
            search_query += f" severity:{severity}"

        results = await self._search_all_owners(
            query=search_query,
            entity_type=entity_type,
            limit=limit,
        )

        # Filter for security-related entities
        security_results = [
            r
            for r in results
            if r.get("metadata", {}).get("type") in SECURITY_ENTITY_TYPES
            or any(tag in r.get("tags", []) for tag in _SECURITY_TAGS)
        ]

        return security_results

    async def get_host_context(
        self,
        host_ip: str,
        depth: int = 2,
    ) -> dict[str, Any]:
        """
        Get full context for a host including services and vulnerabilities.

        Args:
            host_ip: Host IP address
            depth: Relationship traversal depth

        Returns:
            Host context with related entities
        """
        await self.ensure_initialized()

        # Search for the host entity
        host_results = await self._search_all_owners(
            query=f"Host: {host_ip}",
            limit=1,
        )

        if not host_results:
            return {"host": host_ip, "found": False}

        host_entity = host_results[0]

        # Get related entities (services, vulnerabilities)
        related = await self._related_all_owners(
            entity_name=host_entity.get("name", f"Host: {host_ip}"),
            max_depth=depth,
        )

        return {
            "host": host_ip,
            "found": True,
            "entity": host_entity,
            "related": related,
        }

    def _categorize_assessment_entities(
        self, entities: list[dict[str, Any]]
    ) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
        """
        Categorize assessment entities by type.

        Issue #620.
        """
        hosts, services, vulnerabilities, other = [], [], [], []
        for entity in entities:
            entity_type = entity.get("metadata", {}).get("type", "")
            if entity_type == "target_host":
                hosts.append(entity)
            elif entity_type == "service":
                services.append(entity)
            elif entity_type == "vulnerability":
                vulnerabilities.append(entity)
            else:
                other.append(entity)
        return hosts, services, vulnerabilities, other

    def _compute_severity_distribution(self, vulnerabilities: list[dict[str, Any]]) -> dict[str, int]:
        """
        Compute severity distribution from vulnerability entities.

        Issue #620.
        """
        severity_counts: dict[str, int] = {}
        for vuln in vulnerabilities:
            sev = vuln.get("metadata", {}).get("severity", "unknown")
            severity_counts[sev] = severity_counts.get(sev, 0) + 1
        return severity_counts

    async def get_assessment_summary(self, assessment_id: str) -> dict[str, Any]:
        """
        Get a summary of all entities for an assessment.

        Args:
            assessment_id: Assessment UUID

        Returns:
            Summary with counts and key findings
        """
        await self.ensure_initialized()
        all_results = await self._search_all_owners(query=f"assessment_id:{assessment_id}", limit=500)
        hosts, services, vulnerabilities, _ = self._categorize_assessment_entities(all_results)
        severity_counts = self._compute_severity_distribution(vulnerabilities)
        critical_vulns = [v for v in vulnerabilities if v.get("metadata", {}).get("severity") == "critical"][:5]
        return {
            "assessment_id": assessment_id,
            "total_entities": len(all_results),
            "hosts": len(hosts),
            "services": len(services),
            "vulnerabilities": len(vulnerabilities),
            "severity_distribution": severity_counts,
            "critical_vulns": critical_vulns,
        }

    async def _index_host_finding(
        self,
        assessment_id: str,
        ip: str,
        hostname: str | None,
        status: str,
        os_guess: str | None,
        metadata: dict[str, Any] | None,
    ) -> None:
        """Index host finding in ChromaDB for semantic search. Issue #260."""
        try:
            text = f"Host {ip} ({hostname or 'unknown'}) status={status}"
            if os_guess:
                text += f" os={os_guess}"
            finding_metadata = {
                "type": "host",
                "assessment_id": assessment_id,
                "ip": ip,
            }
            await self._findings_index.index_finding(
                finding_id=f"host_{assessment_id}_{ip}",
                text=text,
                metadata=finding_metadata,
            )
        except Exception as e:
            logger.warning("Failed to index host finding in ChromaDB: %s", e)

    async def _index_service_finding(
        self,
        assessment_id: str,
        host_ip: str,
        port: int,
        protocol: str,
        service_name: str | None,
        version: str | None,
        product: str | None,
    ) -> None:
        """Index service finding in ChromaDB. Issue #260."""
        try:
            svc = service_name or "unknown"
            text = f"Service {svc} on {host_ip}:{port}/{protocol}"
            if version:
                text += f" version={version}"
            if product:
                text += f" product={product}"
            finding_metadata = {
                "type": "service",
                "assessment_id": assessment_id,
                "host_ip": host_ip,
                "port": port,
            }
            finding_id = f"service_{assessment_id}_{host_ip}_{port}_{protocol}"
            await self._findings_index.index_finding(finding_id, text, finding_metadata)
        except Exception as e:
            logger.warning("Failed to index service in ChromaDB: %s", e)

    async def _index_vulnerability_finding(
        self,
        assessment_id: str,
        host_ip: str,
        vuln_name: str,
        severity: str,
        description: str,
        affected_port: int | None,
        affected_service: str | None,
    ) -> None:
        """Index vulnerability finding in ChromaDB. Issue #260."""
        try:
            text = f"Vulnerability {vuln_name} severity={severity.upper()} on {host_ip}"
            if description:
                text += f" - {description}"
            if affected_port and affected_service:
                text += f" affects {affected_service}:{affected_port}"
            finding_metadata = {
                "type": "vulnerability",
                "assessment_id": assessment_id,
                "host_ip": host_ip,
                "severity": severity,
            }
            finding_id = f"vuln_{assessment_id}_{host_ip}_{vuln_name}"
            await self._findings_index.index_finding(finding_id, text, finding_metadata)
        except Exception as e:
            logger.warning("Failed to index vulnerability in ChromaDB: %s", e)

    async def search_findings_semantic(
        self,
        query: str,
        severity: str | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        """
        Search security findings using semantic similarity.

        Args:
            query: Search query
            severity: Optional severity filter (critical/high/medium/low)
            entity_type: Optional type filter (host/service/vulnerability)

        Returns:
            ChromaDB query results
        """
        where = and_where(
            {"severity": severity} if severity else None,
            {"type": entity_type} if entity_type else None,
        )
        try:
            return await self._findings_index.search_findings(query=query, n_results=10, where=where)
        except Exception as e:
            logger.error("Failed to search findings in ChromaDB: %s", e)
            return {"ids": [], "documents": [], "metadatas": [], "distances": []}


# Singleton instance (thread-safe)
import asyncio as _asyncio_lock

_security_memory: SecurityMemoryIntegration | None = None
_security_memory_lock = _asyncio_lock.Lock()


async def get_security_memory_integration() -> SecurityMemoryIntegration:
    """Get or create the security memory integration singleton (thread-safe)."""
    global _security_memory
    if _security_memory is None:
        async with _security_memory_lock:
            # Double-check after acquiring lock
            if _security_memory is None:
                _security_memory = SecurityMemoryIntegration()
                await _security_memory.initialize()
    return _security_memory
