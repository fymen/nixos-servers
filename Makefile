.PHONY: check report compare
export SOURCE

check:
	python3 -IB checks/verify.py check

report:
	python3 -IB checks/verify.py report

compare: check
	python3 -IB checks/verify.py compare

export MAINT_FORMAT := $(or $(FORMAT),text)
export MAINT_CACHE := $(or $(CACHE),0)
export DOCTOR_FORMAT := $(MAINT_FORMAT)
export HOST
.PHONY: inspect impact lint unit verify cost doctor rollout-plan scan-secrets check-all check-public cost-gate
inspect impact lint unit:
	python3 -B scripts/maintenance.py $@
verify cost:
	python3 -B scripts/maintenance.py $@ "$$HOST"
doctor:
	python3 -IB scripts/doctor.py "$$HOST"
rollout-plan:
	python3 -IB scripts/rollout.py rollout-plan "$$HOST"
scan-secrets:
	python3 -IB scripts/ci_checks.py scan
check-all:
	nix eval --offline --no-update-lock-file --option allow-import-from-derivation false --json '.#lib.hostChecks'
check-public:
	nix eval --no-update-lock-file --option allow-import-from-derivation false --json '.#lib.publicHostChecks'
cost-gate:
	python3 -IB scripts/ci_checks.py gate

.PHONY: parity ci
parity: check
	python3 -B checks/parity.py
ci: check lint unit scan-secrets
	$(MAKE) check-public
