#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: aws-cost-estimator.py -- "cost-explain", a read-only AWS cost
CLI built on boto3 that explains month-over-month cost deltas per resource, flags idle EBS
volumes / Elastic IPs / ALBs with Price List API rate estimates, audits required tags, and
prints a least-privilege IAM policy.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI for Linux/Termux (shebang
  "#!/data/data/com.termux/files/usr/bin/env python"). Import boto3 and
  botocore.exceptions.BotoCoreError/ClientError inside a try; on ImportError print to stderr
  "Missing dependency: install boto3 with `python -m pip install boto3`." and raise
  SystemExit(2).
- Strictly read-only AWS access. Subcommands: delta, idle, tag-audit, iam-policy; global
  -p/--profile selects an AWS shared-config profile.

PUBLIC INTERFACE (exact signatures)
- money(value: float) -> str: return f"${value:,.2f}".
- aws_session(profile: str | None) -> boto3.Session: Session(profile_name=profile) if profile
  else Session().
- client(session: boto3.Session, service: str, region: str): session.client(service,
  region_name=region).
- iter_pages(api: Any, operation: str, **kwargs: Any): generator; api.get_paginator(operation)
  then yield every page from .paginate(**kwargs).
- parse_month_period(value: str) -> tuple[dt.date, dt.date]: re.fullmatch
  r"(\d{4}-\d{2}-\d{2}):(\d{4}-\d{2}-\d{2})"; no match -> ValueError "Period must be START:END
  using YYYY-MM-DD dates (END is exclusive)."; unless both dates are day 1 and start < end ->
  ValueError "Use month boundaries, e.g. 2026-10-01:2026-11-01.".
- previous_period(start: dt.date, end: dt.date) -> tuple[dt.date, dt.date]: months =
  (end.year-start.year)*12 + end.month-start.month; shift start back that many whole months via
  month-index arithmetic (index = y*12 + m - 1 - count; date(index//12, index%12 + 1, 1));
  return (shifted, start).
- cost_value(metrics: dict[str, Any], name: str='UnblendedCost') -> float:
  float(metrics[name]["Amount"]); 0.0 on KeyError/TypeError/ValueError.
- fetch_costs(session: boto3.Session, start: dt.date, end: dt.date) ->
  tuple[dict[tuple[str, str], float],]: Cost Explorer client always pinned to us-east-1;
  get_cost_and_usage(TimePeriod={Start/End isoformat}, Granularity="MONTHLY",
  Metrics=["UnblendedCost", "AmortizedCost"], GroupBy=[DIMENSION SERVICE, DIMENSION
  RESOURCE_ID]); return (total summed over ResultsByTime, {(service, resource_id): amount});
  skip resource ids that are empty or "NoResourceId"; missing key[0] -> "Unknown service".
- tag_inventory(session: boto3.Session, region: str) -> dict[str, dict[str, str]]:
  resourcegroupstaggingapi get_resources via iter_pages; id = arn.rsplit("/", 1)[-1]
  .rsplit(":", 1)[-1]; value = {tag Key: Value}.
- resource_creation_date(session: boto3.Session, region: str, resource_id: str) -> str | None:
  best-effort, never raises: "vol-" -> describe_volumes .Volumes[0].CreateTime; "i-" ->
  describe_instances .Instances LaunchTime; "nat-" -> describe_nat_gateways .NatGateways[0]
  .CreateTime; "db-"/"database-" -> RDS describe_db_instances paginated, match DbiResourceId or
  DBInstanceIdentifier .InstanceCreateTime; format "%Y-%m-%d"; on ClientError/BotoCoreError/
  ValueError or no match return None.
- load_price_cache() -> dict[str, Any]: json.loads(PRICE_CACHE_PATH.read_text()); {} on
  OSError/ValueError.
- save_price_cache(cache: dict[str, Any]) -> None: mkdir parents of PRICE_CACHE_PATH; write via
  tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=parent, delete=False) then os.replace
  (atomic); silently ignore OSError (a non-writable cache must not prevent reporting).
- price_per_unit(session: boto3.Session, region: str, service_code: str, product_family: str,
  attribute_matchers: dict[str, str]) -> float | None: see ARCHITECTURE.
- cli_delta(args: list[Any], session: boto3.Session) -> int; cli_idle(...) -> int;
  cli_tag_audit(...) -> int; print_iam_policy() -> int; build_parser() ->
  argparse.ArgumentParser; main() -> int; guard: raise SystemExit(main()).
- Constants: PRICE_CACHE_TTL: int = 7*24*60*60; PRICE_CACHE_PATH = Path.home()/".cache"/
  "cost-explain"/"prices.json"; PRICE_LOCATIONS: dict[str, str] mapping 17 region codes
  (us-east-1/2, us-west-1/2, ca-central-1, ca-west-1, eu-west-1/2/3, eu-central-1, eu-north-1,
  ap-south-1, ap-southeast-1/2, ap-northeast-1/2, sa-east-1) to their AWS display names
  (e.g. "US East (N. Virginia)", "EU (Ireland)", "Asia Pacific (Tokyo)", "South America
  (Sao Paulo)").

CLI SURFACE (argparse; prog="cost-explain"; description="Read-only AWS cost attribution,
idle-resource checks, and tag audit."; subparsers dest="command", required=True)
- Global: -p/--profile, help "AWS shared-config profile".
- delta: -P/--period required ("Complete month range START:END; END exclusive"); -r/--region
  default "us-east-1" ("Region for resource metadata (default: us-east-1)"); -m/--min-usd
  type float default 0.01 ("Minimum absolute resource delta"); -l/--limit type int default 20
  ("Maximum contributors to display").
- idle: -R/--region required; -M/--min-usd type float default 0.0 ("Minimum monthly estimate to
  display"); -L/--lookback-days type int default 14.
- tag-audit: -e/--region required; -E/--require required ("Comma-separated required tag keys").
- iam-policy: no flags.
- main() validates via parser.error (exit 2): "--min-usd must be non-negative",
  "--lookback-days must be at least 1", "--limit must be at least 1", using getattr defaults
  0/1/1 so non-applicable subcommands skip validation.

COMMAND SEMANTICS
- delta: prior period = previous_period(start, end); fetch both via fetch_costs. On ClientError
  whose response Error Code is "ValidationException" or "InvalidParameterValue" or whose
  Message uppercased contains "RESOURCE_ID": print to stderr the fixed guidance (enable
  resource-level data in Cost Explorer preferences, 12-24 hour activation delay written as
  "12" + chr(8211) + "24 hour", coverage varies by service and granularity, cost-allocation
  tags are separate, suffixed "AWS returned: {message}") and return 1; other ClientError
  propagates to main. Header: "COST DELTA (ESTIMATE) " then prior_start formatted "%b %-d",
  chr(8211), prior_end minus one day "%b %-d", " vs ", start "%b %-d", chr(8211), end minus one
  day "%b %-d", ": " + ("+" if delta >= 0 else "") + money(delta) + " (from " + money(prior) +
  " to " + money(current) + ")". Then "TOP RESOURCE CONTRIBUTORS (rounded to cents)". Per-key
  delta over union of current/prior keys, keep abs >= min_usd, sort by abs descending; tags =
  tag_inventory ({} on ClientError/BotoCoreError); for top --limit rows print "  {amount:+.2f}
  {service}  {display_id}" with display_id = Name/name tag else rid, plus " (created
  {date})" when resource_creation_date returns one. No rows -> "  No resource-level changes met
  the threshold.". Close with the fixed note that amounts are billed-cost estimates rounded to
  cents, Savings Plans/Reserved Instances/credits/resource-ID coverage affect attribution, and
  no on-demand-equivalent total is computed.
- idle: three probes, each printing "Warning: could not ...: {error}" to stderr on
  ClientError/BotoCoreError and continuing. (1) Unattached EBS: iter_pages(ec2,
  "describe_volumes", Filters=[{"Name": "status", "Values": ["available"]}]); gp3 rate =
  price_per_unit(session, region, "AmazonEC2", "Storage", {"volumeApiName": "gp3"}); monthly =
  size * rate only when VolumeType == "gp3" and rate is not None, else None; description
  "unattached EBS {VolumeId or (unknown volume)} ({type}, {size} GB; created {CreateTime
  %Y-%m-%d or unknown})". (2) Unassociated Elastic IPs: describe_addresses; entries without
  AssociationId; rate = price_per_unit(session, region, "AmazonEC2", "IP Address",
  {"usagetype": "PublicIPv4"}); monthly = rate * 730 or None; "unassociated Elastic IP
  {AllocationId or PublicIp or unknown}". (3) Idle ALBs: elbv2 + cloudwatch clients; window =
  now(UTC) back --lookback-days; for each Type=="application" LB call get_metric_statistics(
  Namespace="AWS/ApplicationELB", MetricName="RequestCount", Dimensions=[{"Name":
  "LoadBalancer", "Value": arn suffix after ":loadbalancer/"}], Period=86400,
  Statistics=["Sum"]); append (None, "idle ALB {name} (0 requests in {N}d; ALB rate
  unavailable)") only when datapoints exist and every Sum == 0.0 -- missing datapoints are NOT
  proof of idleness. Output: "IDLE RESOURCE CHECK (ESTIMATES; {region}; lookback {N} days)";
  "Potential monthly savings with rates available: {money(sum of non-None amounts)}" when that
  sum >= min_usd, else the same prefix with "below threshold or unavailable"; visible findings
  = amount None or >= min_usd, sorted descending with None keyed as -1 via finding_line ->
  "  {value:>14}  {description}" where value = f"{money(amount)}/mo" or "rate unavailable";
  no visible findings -> "  No findings met the threshold."; closing note: rates from the AWS
  Price List API cached locally up to 7 days, missing rates shown as unavailable not guessed,
  estimates exclude taxes and discounts.
- tag-audit: required = non-blank comma-split of --require; empty -> "Specify at least one
  required tag key." on stderr, return 2. Inventory = known_resource_inventory(session, region)
  = tag_inventory plus EC2 instances and EBS volumes (iter_pages describe_instances with
  Instances flattened from Reservations, and describe_volumes; per-operation warnings on error;
  keyed by InstanceId/VolumeId -> tag map; union overwrites). Header "TAG AUDIT (read-only)
  {region}; required: {sorted keys ', '-joined}" then "Checked {N} resources exposed by
  Resource Groups Tagging API plus EC2 instances and EBS volumes."; per offender sorted by rid:
  "  {rid}: missing {sorted absent ', '-joined}" then a coverage note (not a complete
  account-wide inventory; Tagging API misses untagged resources; supplemented with EC2
  instances and EBS volumes only); else "No missing required tags found in the checked
  inventory.". Inventory read failure -> stderr message, return 1.
- iam-policy: print json.dumps(policy, indent=2) of the exact policy: Version "2012-10-17", one
  statement Sid "CostExplainReadOnly", Effect "Allow", Resource "*", Action list exactly:
  ce:GetCostAndUsage, resourcegroupstaggingapi:GetResources, ec2:DescribeAddresses,
  ec2:DescribeInstances, ec2:DescribeNatGateways, ec2:DescribeVolumes,
  elasticloadbalancing:DescribeLoadBalancers, cloudwatch:GetMetricStatistics,
  pricing:GetProducts, rds:DescribeDBInstances; then a paragraph starting "\n" explaining no
  write actions, add only needed read permissions, and that resource-level data / tag
  activation are configured in the AWS Billing console. Return 0.
- main() error mapping: ValueError -> "Error: {error}" stderr, return 2; ClientError/
  BotoCoreError -> "AWS request failed: {error}" stderr, return 1; fallthrough return 2.

ARCHITECTURE & ALGORITHMS
- price_per_unit: location = PRICE_LOCATIONS.get(region); unknown region -> None. Cache key =
  "|".join([region, service_code, product_family, json.dumps(attribute_matchers,
  sort_keys=True)]); a cached entry with now - timestamp < PRICE_CACHE_TTL returns its rate
  (possibly None). Otherwise query the pricing client (us-east-1) get_products with Filters
  [TERM_MATCH location, TERM_MATCH productFamily], MaxResults 100, NextToken loop; per
  PriceList JSON require every attribute_matchers value to appear case-insensitively as a
  substring of attributes[key]; walk terms.OnDemand -> priceDimensions; accept a dimension when
  pricePerUnit.USD is not None, beginRange == 0 (float of "0"), and unit in {"GB-Mo", "Hrs",
  "Hours", "GB"}; cache {"timestamp": int UTC epoch, "rate": float} via save_price_cache and
  return it. No match -> cache rate None, return None. ClientError/BotoCoreError/ValueError/
  KeyError/TypeError -> return None (uncached).
- Cost Explorer and pricing clients are always created in us-east-1 regardless of --region;
  --region governs resource-metadata services (EC2/RDS/ELB/CloudWatch/Tagging).

EDGE CASES & ERROR HANDLING
- Empty/whitespace --require list, malformed or non-month-boundary periods, negative --min-usd,
  --lookback-days < 1, --limit < 1: exit 2 with the exact messages above.
- Never guess prices: unavailable rates display "rate unavailable" and add nothing to savings.
- Corrupt or unwritable price cache degrades to empty cache / skipped save.
- Tag lookups failing mid-report degrade to empty tag maps, not failure.

NON-FUNCTIONAL
- Deterministic ordering: contributors by |delta| desc; idle findings by amount desc (None as
  -1); tag-audit by resource id; missing tag keys sorted.
- Atomic price-cache writes (temp file in cache dir + os.replace).
- "%b %-d" day formatting relies on glibc strftime (fine for the Linux/Termux targets)."""

from __future__ import annotations
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
from typing import Any


try:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:
    print("Missing dependency: install boto3 with `python -m pip install boto3`.", file=sys.stderr)
    raise SystemExit(2)

PRICE_CACHE_TTL: int = 7 * 24 * 60 * 60
PRICE_CACHE_PATH = Path.home() / ".cache" / "cost-explain" / "prices.json"
PRICE_LOCATIONS: dict[str, str] = {
    "us-east-1": "US East (N. Virginia)",
    "us-east-2": "US East (Ohio)",
    "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)",
    "ca-central-1": "Canada (Central)",
    "ca-west-1": "Canada West (Calgary)",
    "eu-west-1": "EU (Ireland)",
    "eu-west-2": "EU (London)",
    "eu-west-3": "EU (Paris)",
    "eu-central-1": "EU (Frankfurt)",
    "eu-north-1": "EU (Stockholm)",
    "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)",
    "ap-northeast-1": "Asia Pacific (Tokyo)",
    "ap-northeast-2": "Asia Pacific (Seoul)",
    "sa-east-1": "South America (Sao Paulo)",
}


def money(value: float) -> str:
    return f"${value:,.2f}"


def aws_session(profile: str | None) -> boto3.Session:
    return boto3.Session(profile_name=profile) if profile else boto3.Session()


def client(session: boto3.Session, service: str, region: str):
    return session.client(service, region_name=region)


def iter_pages(api: Any, operation: str, **kwargs: Any):
    """Yield every item from a paginated AWS operation."""
    paginator = api.get_paginator(operation)
    for page in paginator.paginate(**kwargs):
        yield page


def parse_month_period(value: str) -> tuple[dt.date, dt.date]:
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}):(\d{4}-\d{2}-\d{2})", value)
    if not match:
        msg = "Period must be START:END using YYYY-MM-DD dates (END is exclusive)."
        raise ValueError(msg)
    start, end = (dt.date.fromisoformat(x) for x in match.groups())
    if start.day != 1 or end.day != 1 or start >= end:
        msg = "Use month boundaries, e.g. 2026-10-01:2026-11-01."
        raise ValueError(msg)
    return start, end


def previous_period(start: dt.date, end: dt.date) -> tuple[dt.date, dt.date]:
    # The CLI accepts complete months; shift the range back by its month count.
    months = (end.year - start.year) * 12 + end.month - start.month

    def shift_month(date: dt.date, count: int) -> dt.date:
        index = date.year * 12 + date.month - 1 - count
        return dt.date(index // 12, index % 12 + 1, 1)

    return shift_month(start, months), start


def cost_value(metrics: dict[str, Any], name: str = "UnblendedCost") -> float:
    try:
        return float(metrics[name]["Amount"])
    except (KeyError, TypeError, ValueError):
        return 0.0


def fetch_costs(session: boto3.Session, start: dt.date, end: dt.date) -> tuple[dict[tuple[str, str], float],]:
    # Cost Explorer is hosted in us-east-1 irrespective of the workload region.
    ce = client(session, "ce", "us-east-1")
    response = ce.get_cost_and_usage(
        TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
        Granularity="MONTHLY",
        Metrics=["UnblendedCost", "AmortizedCost"],
        GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}, {"Type": "DIMENSION", "Key": "RESOURCE_ID"}],
    )
    total = sum(cost_value(item.get("Metrics", {})) for item in response.get("ResultsByTime", []))
    resources: dict[tuple[str, str], float] = {}
    for period in response.get("ResultsByTime", []):
        for group in period.get("Groups", []):
            keys = group.get("Keys", [])
            service_name = keys[0] if keys else "Unknown service"
            resource_id = keys[1] if len(keys) > 1 else ""
            amount = cost_value(group.get("Metrics", {}))
            if resource_id and resource_id != "NoResourceId":
                key = (service_name, resource_id)
                resources[key] = resources.get(key, 0.0) + amount
    return total, resources


def tag_inventory(session: boto3.Session, region: str) -> dict[str, dict[str, str]]:
    """Return tags for resources exposed by Resource Groups Tagging API."""
    tagging = client(session, "resourcegroupstaggingapi", region)
    found: dict[str, dict[str, str]] = {}
    for page in iter_pages(tagging, "get_resources"):
        for item in page.get("ResourceTagMappingList", []):
            arn = item.get("ResourceARN", "")
            rid = arn.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
            found[rid] = {tag["Key"]: tag["Value"] for tag in item.get("Tags", [])}
    return found


def resource_creation_date(session: boto3.Session, region: str, resource_id: str) -> str | None:
    """Best-effort creation dates for common resource IDs; never fails the report."""
    ec2 = client(session, "ec2", region)
    try:
        if resource_id.startswith("vol-"):
            result = ec2.describe_volumes(VolumeIds=[resource_id])
            items = result.get("Volumes", [])
            return items[0].get("CreateTime").strftime("%Y-%m-%d") if items else None
        if resource_id.startswith("i-"):
            result = ec2.describe_instances(InstanceIds=[resource_id])
            for reservation in result.get("Reservations", []):
                for instance in reservation.get("Instances", []):
                    date = instance.get("LaunchTime")
                    return date.strftime("%Y-%m-%d") if date else None
        if resource_id.startswith("nat-"):
            result = ec2.describe_nat_gateways(NatGatewayIds=[resource_id])
            items = result.get("NatGateways", [])
            date = items[0].get("CreateTime") if items else None
            return date.strftime("%Y-%m-%d") if date else None
        if resource_id.startswith(("db-", "database-")):
            rds = client(session, "rds", region)
            for page in iter_pages(rds, "describe_db_instances"):
                for db in page.get("DBInstances", []):
                    if db.get("DbiResourceId") == resource_id or db.get("DBInstanceIdentifier") == resource_id:
                        date = db.get("InstanceCreateTime")
                        return date.strftime("%Y-%m-%d") if date else None
    except (ClientError, BotoCoreError, ValueError):
        pass
    return None


def load_price_cache() -> dict[str, Any]:
    try:
        return json.loads(PRICE_CACHE_PATH.read_text())
    except (OSError, ValueError):
        return {}


def save_price_cache(cache: dict[str, Any]) -> None:
    import tempfile

    try:
        PRICE_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=PRICE_CACHE_PATH.parent, delete=False) as file:
            json.dump(cache, file)
            temp_path = file.name
        os.replace(temp_path, PRICE_CACHE_PATH)
    except OSError:
        # A non-writable cache must not prevent read-only reporting.
        pass


def price_per_unit(
    session: boto3.Session, region: str, service_code: str, product_family: str, attribute_matchers: dict[str, str]
) -> float | None:
    """Look up a matching current USD rate in the AWS Price List API.

    Returns None rather than guessing if the product/rate cannot be matched.
    """
    location = PRICE_LOCATIONS.get(region)
    if not location:
        return None

    cache = load_price_cache()
    cache_key = "|".join([region, service_code, product_family, json.dumps(attribute_matchers, sort_keys=True)])
    cached = cache.get(cache_key)
    now = int(dt.datetime.now(dt.timezone.utc).timestamp())
    if cached and now - cached.get("timestamp", 0) < PRICE_CACHE_TTL:
        return cached.get("rate")

    pricing = client(session, "pricing", "us-east-1")
    filters = [
        {"Type": "TERM_MATCH", "Field": "location", "Value": location},
        {"Type": "TERM_MATCH", "Field": "productFamily", "Value": product_family},
    ]
    try:
        token = None
        while True:
            args = {"ServiceCode": service_code, "Filters": filters, "MaxResults": 100}
            if token:
                args["NextToken"] = token
            response = pricing.get_products(**args)
            for raw in response.get("PriceList", []):
                product = json.loads(raw)
                attributes = product.get("product", {}).get("attributes", {})
                if not all(
                    expected.lower() in str(attributes.get(key, "")).lower()
                    for key, expected in attribute_matchers.items()
                ):
                    continue
                terms = product.get("terms", {}).get("OnDemand", {})
                for term in terms.values():
                    for dimension in term.get("priceDimensions", {}).values():
                        price = dimension.get("pricePerUnit", {}).get("USD")
                        unit = dimension.get("unit", "")
                        begin = float(dimension.get("beginRange", "0") or 0)
                        if price is not None and begin == 0 and unit in {"GB-Mo", "Hrs", "Hours", "GB"}:
                            rate = float(price)
                            cache[cache_key] = {"timestamp": now, "rate": rate}
                            save_price_cache(cache)
                            return rate
            token = response.get("NextToken")
            if not token:
                break
    except (ClientError, BotoCoreError, ValueError, KeyError, TypeError):
        return None

    cache[cache_key] = {"timestamp": now, "rate": None}
    save_price_cache(cache)
    return None


def cli_delta(args: list[Any], session: boto3.Session) -> int:
    start, end = parse_month_period(args.period)
    prior_start, prior_end = previous_period(start, end)
    try:
        current_total, current = fetch_costs(session, start, end)
        prior_total, prior = fetch_costs(session, prior_start, prior_end)
    except ClientError as error:
        message = error.response.get("Error", {}).get("Message", str(error))
        code = error.response.get("Error", {}).get("Code", "")
        if code in {"ValidationException", "InvalidParameterValue"} or "RESOURCE_ID" in message.upper():
            print(
                "Cost Explorer could not group this report by resource ID. Enable resource-level "
                "data in Cost Explorer preferences and allow its 12–24 hour activation delay. "
                "Resource-ID coverage varies by service and granularity; activating cost-allocation "
                "tags is separate and is needed only for tag-based grouping. "
                f"AWS returned: {message}",
                file=sys.stderr,
            )
            return 1
        raise

    delta = current_total - prior_total
    print(
        f"COST DELTA (ESTIMATE) {prior_start:%b %-d}–{prior_end - dt.timedelta(days=1):%b %-d} "
        f"vs {start:%b %-d}–{end - dt.timedelta(days=1):%b %-d}: "
        f"{'+' if delta >= 0 else ''}{money(delta)} "
        f"(from {money(prior_total)} to {money(current_total)})"
    )
    print("TOP RESOURCE CONTRIBUTORS (rounded to cents)")
    changes = []
    for key in current.keys() | prior.keys():
        amount = current.get(key, 0.0) - prior.get(key, 0.0)
        if abs(amount) >= args.min_usd:
            changes.append((amount, key))
    changes.sort(key=lambda item: abs(item[0]), reverse=True)

    try:
        tags = tag_inventory(session, args.region)
    except (ClientError, BotoCoreError):
        tags = {}

    for amount, (service_name, rid) in changes[: args.limit]:
        created = resource_creation_date(session, args.region, rid)
        tag_names = tags.get(rid, {})
        label = tag_names.get("Name") or tag_names.get("name")
        display_id = label or rid
        created_text = f" (created {created})" if created else ""
        print(f"  {amount:+.2f}  {service_name}  {display_id}{created_text}")
    if not changes:
        print("  No resource-level changes met the threshold.")
    print(
        "Note: Cost Explorer amounts are estimates of billed cost, rounded to cents. "
        "Savings Plans, Reserved Instances, credits, and resource-ID coverage can affect attribution. "
        "This report does not calculate an on-demand-equivalent total."
    )
    return 0


def finding_line(amount: float | None, description: str) -> None:
    value = f"{money(amount)}/mo" if amount is not None else "rate unavailable"
    print(f"  {value:>14}  {description}")


def cli_idle(args: list[Any], session: boto3.Session) -> int:
    region = args.region
    ec2 = client(session, "ec2", region)
    findings: list[tuple[float | None, str]] = []

    # Unattached EBS volumes: report only when the current rate is found.
    try:
        volume_rate = price_per_unit(session, region, "AmazonEC2", "Storage", {"volumeApiName": "gp3"})
        for page in iter_pages(ec2, "describe_volumes", Filters=[{"Name": "status", "Values": ["available"]}]):
            for volume in page.get("Volumes", []):
                size = int(volume.get("Size", 0))
                volume_type = volume.get("VolumeType", "unknown")
                rate = volume_rate if volume_type == "gp3" else None
                monthly = size * rate if rate is not None else None
                vol_id = volume.get("VolumeId", "(unknown volume)")
                age = volume.get("CreateTime")
                age_text = age.strftime("%Y-%m-%d") if age else "unknown"
                findings.append((monthly, f"unattached EBS {vol_id} ({volume_type}, {size} GB; created {age_text})"))
    except (ClientError, BotoCoreError) as error:
        print(f"Warning: could not list EBS volumes: {error}", file=sys.stderr)

    # Unassociated Elastic IPs.
    try:
        eip_rate = price_per_unit(session, region, "AmazonEC2", "IP Address", {"usagetype": "PublicIPv4"})
        addresses = ec2.describe_addresses().get("Addresses", [])
        for address in addresses:
            if not address.get("AssociationId"):
                identifier = address.get("AllocationId") or address.get("PublicIp", "unknown")
                findings.append((
                    eip_rate * 730 if eip_rate is not None else None,
                    f"unassociated Elastic IP {identifier}",
                ))
    except (ClientError, BotoCoreError) as error:
        print(f"Warning: could not list Elastic IPs: {error}", file=sys.stderr)

    # ALBs with no requests throughout the requested lookback window.
    try:
        elb = client(session, "elbv2", region)
        cloudwatch = client(session, "cloudwatch", region)
        end = dt.datetime.now(dt.timezone.utc)
        start = end - dt.timedelta(days=args.lookback_days)
        for page in iter_pages(elb, "describe_load_balancers"):
            for lb in page.get("LoadBalancers", []):
                if lb.get("Type") != "application":
                    continue
                arn = lb.get("LoadBalancerArn", "")
                dimension = arn.split(":loadbalancer/", 1)[-1]
                metric = cloudwatch.get_metric_statistics(
                    Namespace="AWS/ApplicationELB",
                    MetricName="RequestCount",
                    Dimensions=[{"Name": "LoadBalancer", "Value": dimension}],
                    StartTime=start,
                    EndTime=end,
                    Period=86400,
                    Statistics=["Sum"],
                )
                points = metric.get("Datapoints", [])
                # No datapoints is not proof of idleness; avoid claiming a saving.
                if points and all(float(point.get("Sum", 0)) == 0 for point in points):
                    name = lb.get("LoadBalancerName", arn)
                    findings.append((
                        None,
                        f"idle ALB {name} (0 requests in {args.lookback_days}d; ALB rate unavailable)",
                    ))
    except (ClientError, BotoCoreError) as error:
        print(f"Warning: could not check ALB metrics: {error}", file=sys.stderr)

    print(f"IDLE RESOURCE CHECK (ESTIMATES; {region}; lookback {args.lookback_days} days)")
    known_savings = sum(amount for amount, _ in findings if amount is not None)
    if known_savings >= args.min_usd:
        print(f"Potential monthly savings with rates available: {money(known_savings)}")
    else:
        print("Potential monthly savings with rates available: below threshold or unavailable")
    visible = [item for item in findings if item[0] is None or item[0] >= args.min_usd]
    if not visible:
        print("  No findings met the threshold.")
    for amount, description in sorted(visible, key=lambda item: item[0] if item[0] is not None else -1, reverse=True):
        finding_line(amount, description)
    print(
        "Rates are retrieved from the AWS Price List API and cached locally for up to 7 days. "
        "A missing rate is shown as unavailable, not guessed; estimates exclude taxes and discounts."
    )
    return 0


def known_resource_inventory(session: boto3.Session, region: str) -> dict[str, dict[str, str]]:
    """Supplement Tagging API results with common EC2 resources, including untagged ones."""
    inventory = tag_inventory(session, region)
    ec2 = client(session, "ec2", region)
    for operation, response_key, id_key in (
        ("describe_instances", "Reservations", "InstanceId"),
        ("describe_volumes", "Volumes", "VolumeId"),
    ):
        try:
            for page in iter_pages(ec2, operation):
                if response_key == "Reservations":
                    items = [
                        instance
                        for reservation in page.get(response_key, [])
                        for instance in reservation.get("Instances", [])
                    ]
                else:
                    items = page.get(response_key, [])
                for item in items:
                    rid = item.get(id_key)
                    if rid:
                        inventory[rid] = {tag["Key"]: tag["Value"] for tag in item.get("Tags", [])}
        except (ClientError, BotoCoreError) as error:
            print(f"Warning: could not enumerate {operation}: {error}", file=sys.stderr)
    return inventory


def cli_tag_audit(args: list[Any], session: boto3.Session) -> int:
    required = {key.strip() for key in args.require.split(",") if key.strip()}
    if not required:
        print("Specify at least one required tag key.", file=sys.stderr)
        return 2
    try:
        inventory = known_resource_inventory(session, args.region)
    except (ClientError, BotoCoreError) as error:
        print(f"Could not read the resource inventory: {error}", file=sys.stderr)
        return 1

    missing = [(rid, sorted(required - set(tags))) for rid, tags in inventory.items() if required - set(tags)]
    print(f"TAG AUDIT (read-only) {args.region}; required: {', '.join(sorted(required))}")
    print(
        f"Checked {len(inventory)} resources exposed by Resource Groups Tagging API plus EC2 instances and EBS volumes."
    )
    if not missing:
        print("No missing required tags found in the checked inventory.")
    else:
        for rid, absent in sorted(missing):
            print(f"  {rid}: missing {', '.join(absent)}")
        print(
            "Coverage note: this audit is not a complete account-wide inventory. "
            "The Tagging API does not enumerate every untagged resource; this version "
            "supplements it with EC2 instances and EBS volumes only."
        )
    return 0


def print_iam_policy() -> int:
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "CostExplainReadOnly",
                "Effect": "Allow",
                "Action": [
                    "ce:GetCostAndUsage",
                    "resourcegroupstaggingapi:GetResources",
                    "ec2:DescribeAddresses",
                    "ec2:DescribeInstances",
                    "ec2:DescribeNatGateways",
                    "ec2:DescribeVolumes",
                    "elasticloadbalancing:DescribeLoadBalancers",
                    "cloudwatch:GetMetricStatistics",
                    "pricing:GetProducts",
                    "rds:DescribeDBInstances",
                ],
                "Resource": "*",
            }
        ],
    }
    print(json.dumps(policy, indent=2))
    print(
        "\nThis policy contains no write actions. Add only the read permissions needed "
        "for the services and commands you use. Cost Explorer resource-level data and "
        "tag activation are configured separately in the AWS Billing console."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cost-explain", description="Read-only AWS cost attribution, idle-resource checks, and tag audit."
    )
    parser.add_argument("-p", "--profile", help="AWS shared-config profile")
    subparsers = parser.add_subparsers(dest="command", required=True)

    delta = subparsers.add_parser("delta", help="Compare month-over-month costs by resource")
    delta.add_argument("-P", "--period", required=True, help="Complete month range START:END; END exclusive")
    delta.add_argument("-r", "--region", default="us-east-1", help="Region for resource metadata (default: us-east-1)")
    delta.add_argument("-m", "--min-usd", type=float, default=0.01, help="Minimum absolute resource delta")
    delta.add_argument("-l", "--limit", type=int, default=20, help="Maximum contributors to display")

    idle = subparsers.add_parser("idle", help="Find common idle resources")
    idle.add_argument("-R", "--region", required=True)
    idle.add_argument("-M", "--min-usd", type=float, default=0.0, help="Minimum monthly estimate to display")
    idle.add_argument("-L", "--lookback-days", type=int, default=14)

    audit = subparsers.add_parser("tag-audit", help="Find missing required tags")
    audit.add_argument("-e", "--region", required=True)
    audit.add_argument("-E", "--require", required=True, help="Comma-separated required tag keys")

    subparsers.add_parser("iam-policy", help="Print a starting read-only IAM policy")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "min_usd", 0) < 0:
        parser.error("--min-usd must be non-negative")
    if getattr(args, "lookback_days", 1) < 1:
        parser.error("--lookback-days must be at least 1")
    if getattr(args, "limit", 1) < 1:
        parser.error("--limit must be at least 1")
    if args.command == "iam-policy":
        return print_iam_policy()

    try:
        session = aws_session(args.profile)
        if args.command == "delta":
            return cli_delta(args, session)
        if args.command == "idle":
            return cli_idle(args, session)
        if args.command == "tag-audit":
            return cli_tag_audit(args, session)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except (ClientError, BotoCoreError) as error:
        print(f"AWS request failed: {error}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
