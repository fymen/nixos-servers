.PHONY: check report compare
export SOURCE

check:
	python3 -IB checks/verify.py check

report:
	python3 -IB checks/verify.py report

compare: check
	python3 -IB checks/verify.py compare
