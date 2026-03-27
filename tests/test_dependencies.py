"""Tests for cross-resource dependency analysis module.

Covers VPC peering, RDS read replicas, S3 cross-region replication,
IAM region-specific ARN detection, and region-locked resource identification.
All AWS API calls are mocked via unittest.mock.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from src.models.inventory import Dependency, DiscoveredResource, ResourceAttributes
from src.tools.impact_assessor.dependencies import (
    _check_iam_region_arns,
    _check_rds_read_replicas,
    _check_region_locked_resources,
    _check_s3_replication,
    _check_vpc_peering,
    analyze_dependencies,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_resource(
    resource_id: str = "arn:aws:ec2:us-east-1:123:instance/i-abc",
    resource_type: str = "AWS::EC2::Instance",
    service: str = "EC2",
    region: str = "us-east-1",
) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=resource_id,
        resource_type=resource_type,
        service=service,
        region=region,
    )


# ---------------------------------------------------------------------------
# VPC Peering
# ---------------------------------------------------------------------------

class TestVpcPeering:
    """Tests for _check_vpc_peering."""

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_cross_region_peering_accepter(self, mock_client_ctor):
        """Peering where accepter is in a different region is flagged."""
        mock_ec2 = MagicMock()
        mock_client_ctor.return_value = mock_ec2
        mock_paginator = MagicMock()
        mock_ec2.get_paginator.return_value = mock_paginator
        mock_paginator.paginate.return_value = [
            {
                "VpcPeeringConnections": [
                    {
                        "VpcPeeringConnectionId": "pcx-111",
                        "AccepterVpcInfo": {"Region": "eu-west-1"},
                        "RequesterVpcInfo": {"Region": "us-east-1"},
                    }
                ]
            }
        ]

        deps = _check_vpc_peering("us-east-1")

        assert len(deps) == 1
        assert deps[0].type == "vpc_peering"
        assert deps[0].related_resource_id == "pcx-111"
        assert "eu-west-1" in deps[0].description

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_cross_region_peering_requester(self, mock_client_ctor):
        """Peering where requester is in a different region is flagged."""
        mock_ec2 = MagicMock()
        mock_client_ctor.return_value = mock_ec2
        mock_paginator = MagicMock()
        mock_ec2.get_paginator.return_value = mock_paginator
        mock_paginator.paginate.return_value = [
            {
                "VpcPeeringConnections": [
                    {
                        "VpcPeeringConnectionId": "pcx-222",
                        "AccepterVpcInfo": {"Region": "us-east-1"},
                        "RequesterVpcInfo": {"Region": "ap-southeast-1"},
                    }
                ]
            }
        ]

        deps = _check_vpc_peering("us-east-1")

        assert len(deps) == 1
        assert deps[0].type == "vpc_peering"
        assert "ap-southeast-1" in deps[0].description

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_same_region_peering_not_flagged(self, mock_client_ctor):
        """Peering within the same region is not flagged."""
        mock_ec2 = MagicMock()
        mock_client_ctor.return_value = mock_ec2
        mock_paginator = MagicMock()
        mock_ec2.get_paginator.return_value = mock_paginator
        mock_paginator.paginate.return_value = [
            {
                "VpcPeeringConnections": [
                    {
                        "VpcPeeringConnectionId": "pcx-333",
                        "AccepterVpcInfo": {"Region": "us-east-1"},
                        "RequesterVpcInfo": {"Region": "us-east-1"},
                    }
                ]
            }
        ]

        deps = _check_vpc_peering("us-east-1")
        assert len(deps) == 0

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_api_error_returns_empty(self, mock_client_ctor):
        """API errors are caught and return empty list."""
        from botocore.exceptions import ClientError

        mock_ec2 = MagicMock()
        mock_client_ctor.return_value = mock_ec2
        mock_ec2.get_paginator.side_effect = ClientError(
            {"Error": {"Code": "UnauthorizedAccess", "Message": "denied"}},
            "DescribeVpcPeeringConnections",
        )

        deps = _check_vpc_peering("us-east-1")
        assert deps == []


# ---------------------------------------------------------------------------
# RDS Read Replicas
# ---------------------------------------------------------------------------

class TestRdsReadReplicas:
    """Tests for _check_rds_read_replicas."""

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_read_replica_detected(self, mock_client_ctor):
        """A read replica is flagged as a replication dependency."""
        mock_rds = MagicMock()
        mock_client_ctor.return_value = mock_rds
        mock_paginator = MagicMock()
        mock_rds.get_paginator.return_value = mock_paginator
        mock_paginator.paginate.return_value = [
            {
                "DBInstances": [
                    {
                        "DBInstanceIdentifier": "my-replica",
                        "ReadReplicaSourceDBInstanceIdentifier": "my-primary",
                        "ReadReplicaDBInstanceIdentifiers": [],
                    }
                ]
            }
        ]

        deps = _check_rds_read_replicas("us-east-1")

        assert len(deps) == 1
        assert deps[0].type == "replication"
        assert "my-replica" in deps[0].description
        assert "my-primary" in deps[0].description

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_primary_with_replicas_detected(self, mock_client_ctor):
        """A primary with read replicas is flagged."""
        mock_rds = MagicMock()
        mock_client_ctor.return_value = mock_rds
        mock_paginator = MagicMock()
        mock_rds.get_paginator.return_value = mock_paginator
        mock_paginator.paginate.return_value = [
            {
                "DBInstances": [
                    {
                        "DBInstanceIdentifier": "my-primary",
                        "ReadReplicaSourceDBInstanceIdentifier": "",
                        "ReadReplicaDBInstanceIdentifiers": [
                            "replica-1",
                            "replica-2",
                        ],
                    }
                ]
            }
        ]

        deps = _check_rds_read_replicas("us-east-1")

        assert len(deps) == 2
        assert all(d.type == "replication" for d in deps)

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_standalone_instance_no_deps(self, mock_client_ctor):
        """A standalone RDS instance produces no dependencies."""
        mock_rds = MagicMock()
        mock_client_ctor.return_value = mock_rds
        mock_paginator = MagicMock()
        mock_rds.get_paginator.return_value = mock_paginator
        mock_paginator.paginate.return_value = [
            {
                "DBInstances": [
                    {
                        "DBInstanceIdentifier": "standalone-db",
                        "ReadReplicaSourceDBInstanceIdentifier": "",
                        "ReadReplicaDBInstanceIdentifiers": [],
                    }
                ]
            }
        ]

        deps = _check_rds_read_replicas("us-east-1")
        assert len(deps) == 0


# ---------------------------------------------------------------------------
# S3 Replication
# ---------------------------------------------------------------------------

class TestS3Replication:
    """Tests for _check_s3_replication."""

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_cross_region_replication_detected(self, mock_client_ctor):
        """S3 bucket with enabled cross-region replication is flagged."""
        mock_s3 = MagicMock()
        mock_client_ctor.return_value = mock_s3
        mock_s3.list_buckets.return_value = {
            "Buckets": [{"Name": "my-bucket"}]
        }
        mock_s3.get_bucket_location.return_value = {
            "LocationConstraint": "us-east-1"
        }
        mock_s3.get_bucket_replication.return_value = {
            "ReplicationConfiguration": {
                "Rules": [
                    {
                        "Status": "Enabled",
                        "Destination": {
                            "Bucket": "arn:aws:s3:::my-bucket-replica"
                        },
                    }
                ]
            }
        }

        deps = _check_s3_replication("us-east-1")

        assert len(deps) == 1
        assert deps[0].type == "replication"
        assert "my-bucket" in deps[0].related_resource_id

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_disabled_replication_not_flagged(self, mock_client_ctor):
        """Disabled replication rules are not flagged."""
        mock_s3 = MagicMock()
        mock_client_ctor.return_value = mock_s3
        mock_s3.list_buckets.return_value = {
            "Buckets": [{"Name": "my-bucket"}]
        }
        mock_s3.get_bucket_location.return_value = {
            "LocationConstraint": "us-east-1"
        }
        mock_s3.get_bucket_replication.return_value = {
            "ReplicationConfiguration": {
                "Rules": [
                    {
                        "Status": "Disabled",
                        "Destination": {
                            "Bucket": "arn:aws:s3:::my-bucket-replica"
                        },
                    }
                ]
            }
        }

        deps = _check_s3_replication("us-east-1")
        assert len(deps) == 0

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_bucket_in_other_region_skipped(self, mock_client_ctor):
        """Buckets not in the source region are skipped."""
        mock_s3 = MagicMock()
        mock_client_ctor.return_value = mock_s3
        mock_s3.list_buckets.return_value = {
            "Buckets": [{"Name": "other-region-bucket"}]
        }
        mock_s3.get_bucket_location.return_value = {
            "LocationConstraint": "eu-west-1"
        }

        deps = _check_s3_replication("us-east-1")
        assert len(deps) == 0
        # get_bucket_replication should not be called
        mock_s3.get_bucket_replication.assert_not_called()

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_no_replication_config_not_flagged(self, mock_client_ctor):
        """Buckets without replication config produce no dependencies."""
        from botocore.exceptions import ClientError

        mock_s3 = MagicMock()
        mock_client_ctor.return_value = mock_s3
        mock_s3.list_buckets.return_value = {
            "Buckets": [{"Name": "plain-bucket"}]
        }
        mock_s3.get_bucket_location.return_value = {
            "LocationConstraint": "us-east-1"
        }
        mock_s3.get_bucket_replication.side_effect = ClientError(
            {
                "Error": {
                    "Code": "ReplicationConfigurationNotFoundError",
                    "Message": "not found",
                }
            },
            "GetBucketReplication",
        )

        deps = _check_s3_replication("us-east-1")
        assert len(deps) == 0


# ---------------------------------------------------------------------------
# IAM Region-Specific ARNs
# ---------------------------------------------------------------------------

class TestIamRegionArns:
    """Tests for _check_iam_region_arns."""

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_managed_policy_with_region_arn(self, mock_client_ctor):
        """A managed policy containing a region-specific ARN is flagged."""
        mock_iam = MagicMock()
        mock_client_ctor.return_value = mock_iam

        # Managed policies
        managed_paginator = MagicMock()
        role_paginator = MagicMock()

        def get_paginator(name):
            if name == "list_policies":
                return managed_paginator
            if name == "list_roles":
                return role_paginator
            return MagicMock()

        mock_iam.get_paginator.side_effect = get_paginator

        managed_paginator.paginate.return_value = [
            {
                "Policies": [
                    {
                        "Arn": "arn:aws:iam::123:policy/my-policy",
                        "DefaultVersionId": "v1",
                    }
                ]
            }
        ]
        mock_iam.get_policy_version.return_value = {
            "PolicyVersion": {
                "Document": json.dumps({
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Action": "s3:GetObject",
                            "Resource": "arn:aws:s3:us-east-1:123:my-bucket/*",
                        }
                    ]
                })
            }
        }

        # No roles
        role_paginator.paginate.return_value = [{"Roles": []}]

        deps = _check_iam_region_arns("us-east-1")

        assert len(deps) == 1
        assert deps[0].type == "iam_region_arn"
        assert "my-policy" in deps[0].related_resource_id

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_policy_without_region_arn_not_flagged(self, mock_client_ctor):
        """A policy without region-specific ARNs is not flagged."""
        mock_iam = MagicMock()
        mock_client_ctor.return_value = mock_iam

        managed_paginator = MagicMock()
        role_paginator = MagicMock()

        def get_paginator(name):
            if name == "list_policies":
                return managed_paginator
            if name == "list_roles":
                return role_paginator
            return MagicMock()

        mock_iam.get_paginator.side_effect = get_paginator

        managed_paginator.paginate.return_value = [
            {
                "Policies": [
                    {
                        "Arn": "arn:aws:iam::123:policy/global-policy",
                        "DefaultVersionId": "v1",
                    }
                ]
            }
        ]
        mock_iam.get_policy_version.return_value = {
            "PolicyVersion": {
                "Document": json.dumps({
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Action": "s3:*",
                            "Resource": "*",
                        }
                    ]
                })
            }
        }

        role_paginator.paginate.return_value = [{"Roles": []}]

        deps = _check_iam_region_arns("us-east-1")
        assert len(deps) == 0

    @patch("src.tools.impact_assessor.dependencies.boto3.client")
    def test_inline_policy_with_region_arn(self, mock_client_ctor):
        """An inline policy on a role with a region-specific ARN is flagged."""
        mock_iam = MagicMock()
        mock_client_ctor.return_value = mock_iam

        managed_paginator = MagicMock()
        role_paginator = MagicMock()
        inline_paginator = MagicMock()

        def get_paginator(name):
            if name == "list_policies":
                return managed_paginator
            if name == "list_roles":
                return role_paginator
            if name == "list_role_policies":
                return inline_paginator
            return MagicMock()

        mock_iam.get_paginator.side_effect = get_paginator

        # No managed policies
        managed_paginator.paginate.return_value = [{"Policies": []}]

        # One role with one inline policy
        role_paginator.paginate.return_value = [
            {"Roles": [{"RoleName": "my-role"}]}
        ]
        inline_paginator.paginate.return_value = [
            {"PolicyNames": ["inline-pol"]}
        ]
        mock_iam.get_role_policy.return_value = {
            "PolicyDocument": json.dumps({
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": "lambda:InvokeFunction",
                        "Resource": "arn:aws:lambda:us-east-1:123:function:my-fn",
                    }
                ]
            })
        }

        deps = _check_iam_region_arns("us-east-1")

        assert len(deps) == 1
        assert deps[0].type == "iam_region_arn"
        assert "inline-pol" in deps[0].related_resource_id
        assert "my-role" in deps[0].related_resource_id


# ---------------------------------------------------------------------------
# Region-Locked Resources
# ---------------------------------------------------------------------------

class TestRegionLockedResources:
    """Tests for _check_region_locked_resources."""

    def test_ami_flagged(self):
        """AMIs in the source region are flagged as region-locked."""
        resources = [
            _make_resource(
                resource_id="ami-12345",
                resource_type="AWS::EC2::Image",
                service="EC2",
                region="us-east-1",
            )
        ]
        deps = _check_region_locked_resources(resources, "us-east-1", "eu-west-1")

        assert len(deps) == 1
        assert deps[0].type == "region_locked_resource"
        assert "AMI" in deps[0].description
        assert "eu-west-1" in deps[0].description

    def test_snapshot_flagged(self):
        """EBS snapshots in the source region are flagged."""
        resources = [
            _make_resource(
                resource_id="snap-abc",
                resource_type="AWS::EC2::Snapshot",
                service="EC2",
                region="us-east-1",
            )
        ]
        deps = _check_region_locked_resources(resources, "us-east-1", "eu-west-1")

        assert len(deps) == 1
        assert "EBS snapshot" in deps[0].description

    def test_volume_flagged(self):
        """EBS volumes in the source region are flagged."""
        resources = [
            _make_resource(
                resource_id="vol-xyz",
                resource_type="AWS::EC2::Volume",
                service="EC2",
                region="us-east-1",
            )
        ]
        deps = _check_region_locked_resources(resources, "us-east-1", "eu-west-1")

        assert len(deps) == 1
        assert "EBS volume" in deps[0].description

    def test_non_locked_type_not_flagged(self):
        """Non-region-locked resource types are not flagged."""
        resources = [
            _make_resource(
                resource_id="i-abc",
                resource_type="AWS::EC2::Instance",
                service="EC2",
                region="us-east-1",
            )
        ]
        deps = _check_region_locked_resources(resources, "us-east-1", "eu-west-1")
        assert len(deps) == 0

    def test_resource_in_other_region_not_flagged(self):
        """Resources not in the source region are not flagged."""
        resources = [
            _make_resource(
                resource_id="ami-other",
                resource_type="AWS::EC2::Image",
                service="EC2",
                region="eu-west-1",
            )
        ]
        deps = _check_region_locked_resources(resources, "us-east-1", "eu-west-1")
        assert len(deps) == 0

    def test_multiple_locked_resources(self):
        """Multiple region-locked resources are all flagged."""
        resources = [
            _make_resource(
                resource_id="ami-1",
                resource_type="AWS::EC2::Image",
                region="us-east-1",
            ),
            _make_resource(
                resource_id="snap-1",
                resource_type="AWS::EC2::Snapshot",
                region="us-east-1",
            ),
            _make_resource(
                resource_id="vol-1",
                resource_type="AWS::EC2::Volume",
                region="us-east-1",
            ),
            _make_resource(
                resource_id="i-1",
                resource_type="AWS::EC2::Instance",
                region="us-east-1",
            ),
        ]
        deps = _check_region_locked_resources(resources, "us-east-1", "eu-west-1")
        assert len(deps) == 3
        types = {d.related_resource_id for d in deps}
        assert types == {"ami-1", "snap-1", "vol-1"}


# ---------------------------------------------------------------------------
# Async entry point
# ---------------------------------------------------------------------------

class TestAnalyzeDependencies:
    """Tests for the async analyze_dependencies entry point."""

    @patch("src.tools.impact_assessor.dependencies._check_vpc_peering")
    @patch("src.tools.impact_assessor.dependencies._check_rds_read_replicas")
    @patch("src.tools.impact_assessor.dependencies._check_s3_replication")
    @patch("src.tools.impact_assessor.dependencies._check_iam_region_arns")
    async def test_combines_all_dependency_types(
        self,
        mock_iam,
        mock_s3,
        mock_rds,
        mock_vpc,
    ):
        """analyze_dependencies combines results from all checks."""
        mock_vpc.return_value = [
            Dependency(
                type="vpc_peering",
                related_resource_id="pcx-1",
                description="vpc peering dep",
            )
        ]
        mock_rds.return_value = [
            Dependency(
                type="replication",
                related_resource_id="db-1",
                description="rds replication dep",
            )
        ]
        mock_s3.return_value = [
            Dependency(
                type="replication",
                related_resource_id="bucket-1",
                description="s3 replication dep",
            )
        ]
        mock_iam.return_value = [
            Dependency(
                type="iam_region_arn",
                related_resource_id="policy-1",
                description="iam dep",
            )
        ]

        resources = [
            _make_resource(
                resource_id="ami-1",
                resource_type="AWS::EC2::Image",
                region="us-east-1",
            )
        ]

        deps = await analyze_dependencies(resources, "us-east-1", "eu-west-1")

        assert len(deps) == 5  # 1 vpc + 1 rds + 1 s3 + 1 iam + 1 region-locked
        types = [d.type for d in deps]
        assert "vpc_peering" in types
        assert "replication" in types
        assert "iam_region_arn" in types
        assert "region_locked_resource" in types

    @patch("src.tools.impact_assessor.dependencies._check_vpc_peering")
    @patch("src.tools.impact_assessor.dependencies._check_rds_read_replicas")
    @patch("src.tools.impact_assessor.dependencies._check_s3_replication")
    @patch("src.tools.impact_assessor.dependencies._check_iam_region_arns")
    async def test_empty_when_no_dependencies(
        self,
        mock_iam,
        mock_s3,
        mock_rds,
        mock_vpc,
    ):
        """Returns empty list when no dependencies are found."""
        mock_vpc.return_value = []
        mock_rds.return_value = []
        mock_s3.return_value = []
        mock_iam.return_value = []

        resources = [
            _make_resource(
                resource_id="i-1",
                resource_type="AWS::EC2::Instance",
                region="us-east-1",
            )
        ]

        deps = await analyze_dependencies(resources, "us-east-1", "eu-west-1")
        assert deps == []

    @patch("src.tools.impact_assessor.dependencies._check_vpc_peering")
    @patch("src.tools.impact_assessor.dependencies._check_rds_read_replicas")
    @patch("src.tools.impact_assessor.dependencies._check_s3_replication")
    @patch("src.tools.impact_assessor.dependencies._check_iam_region_arns")
    async def test_region_locked_only(
        self,
        mock_iam,
        mock_s3,
        mock_rds,
        mock_vpc,
    ):
        """Only region-locked deps when API checks return empty."""
        mock_vpc.return_value = []
        mock_rds.return_value = []
        mock_s3.return_value = []
        mock_iam.return_value = []

        resources = [
            _make_resource(
                resource_id="snap-1",
                resource_type="AWS::EC2::Snapshot",
                region="us-east-1",
            ),
            _make_resource(
                resource_id="ami-1",
                resource_type="AWS::EC2::Image",
                region="us-east-1",
            ),
        ]

        deps = await analyze_dependencies(resources, "us-east-1", "eu-west-1")

        assert len(deps) == 2
        assert all(d.type == "region_locked_resource" for d in deps)
