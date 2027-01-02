# Text2BI on AWS

GitHub Actions creates a complete copy of Text2BI on AWS, tests it like a visitor would, and deletes it again. No AWS keys are stored.

| File | What it does |
| --- | --- |
| `access.yml` | Set up once by the account owner: lets this repository deploy, limits what it can create, and emails at $5 and $10 |
| `images.yml` | Private storage for the container images |
| `app.yml` | Network, website, AI worker, queue, database, files and the Spark job |
| `aws.sh` | `deploy`, `spark`, `remove`. The GitHub workflow runs this |
| `check_site.py` | Signs up, adds data, follows a run live and checks that strangers can't see it |

## Set up once

Sign in as the account owner, then from the repository root:

```bash
aws cloudformation deploy --region us-east-1 --stack-name text2bi-access --template-file infra/access.yml \
  --capabilities CAPABILITY_NAMED_IAM --parameter-overrides AlertEmail=you@example.com
```

Add `CreateGitHubProvider=false` if the account already has a GitHub sign-in provider. In another repository, also set `GitHubSubject`.

In the GitHub repository, create an environment named `aws`, limit it to the `main` branch, and add the stack's `GitHubRoleArn` output to
it as the secret `AWS_ROLE_ARN`. Then add the repository variable `AWS_ENABLED=true`.

## Use it

Run **Actions → AWS demo** and choose:

1. `deploy` builds the images, creates everything and tests it.
2. `spark` copies the 2024 taxi trips to S3 and reduces them on four machines.
3. `history` reduces 14 years of trips on eight machines, then asks the website to make the dashboard shown in the main README.
4. `spark-scaling` times Spark on 1, 2, 4 and 8 machines with 14 years of trips, and `user-scaling` imitates up to 10,000 people
   on 1, 2 and 4 website machines. See [`experiments`](../experiments).
5. `remove` deletes everything, including the data.

With the variable `AWS_AUTO_DEPLOY=true`, every change to `main` that passes its checks is deployed too.

## Cost

While it runs, expect roughly 20 US cents an hour, plus a few tens of cents for a Spark run and a few dollars for `spark-scaling`. A forgotten copy is removed after about
six hours (`AWS_KEEP_HOURS`). Budget emails can arrive hours late and don't stop spending, so remove the demo when you finish.

## Safety

- GitHub signs in with a token that lasts at most two hours, and only from the `aws` environment of this repository.
- GitHub can only start CloudFormation for `text2bi-demo` stacks. Roles made by a stack can never exceed `text2bi-boundary`.
- People's AI keys are locked by a KMS key that only the app may use. KMS also checks whose key it is, and CloudTrail records every use.
- The website may call one Bedrock model through its own role, with a daily token limit. No AI key is stored.
- The database, queue and files are private, encrypted, and unreachable from the internet. The website is reachable only through HTTPS on CloudFront.
  Behind CloudFront, traffic to the load balancer is plain HTTP.

## Before keeping it

This is a demo. To keep it running, first add your own domain with HTTPS to the load balancer, turn on database backups and deletion protection,
keep files and the KMS key when the stack is deleted, and run more than one website and worker.
