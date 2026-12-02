# Sourced by up.sh and run.sh: the environment that makes the app (and boto3) use Floci, not real AWS.
#
# The first three are exactly what the ECS task definition sets on a real deployment
# (infra/compute.py, `environment()`); every other setting is read from Parameter Store and
# Secrets Manager inside Floci. The AWS_* lines are what make it Floci instead of Amazon.

export MARKETING_AI_SETTINGS_SOURCE=aws
export MARKETING_AI_ENV=dev
export MARKETING_AI_AWS_REGION="${MARKETING_AI_AWS_REGION:-ap-south-1}"

export AWS_ENDPOINT_URL="http://localhost:${FLOCI_PORT:-4566}"
export AWS_ACCESS_KEY_ID=test        # dummy: Floci accepts any key
export AWS_SECRET_ACCESS_KEY=test    # dummy
export AWS_REGION="${MARKETING_AI_AWS_REGION}"
export AWS_DEFAULT_REGION="${MARKETING_AI_AWS_REGION}"   # the name boto3 itself reads
# A profile from ~/.aws would not change the address, but it must not change the keys either.
unset AWS_PROFILE AWS_SESSION_TOKEN AWS_DEFAULT_PROFILE
