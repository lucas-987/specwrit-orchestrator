# Changelog

## [v0.1.0] - 2026-12-18



### Added

- **config:** Add the JSON Schema of the configuration file ([eaa3366](https://github.com/lucas-987/specwrit-orchestrator/commit/eaa3366ea57110e3ed77a9a91932456640c55ebd))

- **core:** Add the typed values that fill command placeholders ([1a07169](https://github.com/lucas-987/specwrit-orchestrator/commit/1a0716912b30f9c21bccb11f8e0b4bf5ab0eff39))

- **core:** Render command templates from typed values only ([69dcc43](https://github.com/lucas-987/specwrit-orchestrator/commit/69dcc43c1358ecec4d9cc8f81d4f89481732f10c))

- **config:** Parse durations and sizes of the configuration file ([cada4b9](https://github.com/lucas-987/specwrit-orchestrator/commit/cada4b94eb8ee3483a93a8b455214544bdc1ccc3))

- **config:** Load the configuration file into an immutable model ([48c36bd](https://github.com/lucas-987/specwrit-orchestrator/commit/48c36bd6d119d77653485b9891334b8984b09223))

- **config:** Refuse profiles and situations that do not fit together ([71eb2d1](https://github.com/lucas-987/specwrit-orchestrator/commit/71eb2d12cdff212942dca97ce561f902aad063a2))

- **core:** Resolve a situation to a profile, steps and a timeout ([58063ed](https://github.com/lucas-987/specwrit-orchestrator/commit/58063ed2bab0e372057e6788bade5be4b62e307c))

- **config:** Record which keys the file sets ([5ff8832](https://github.com/lucas-987/specwrit-orchestrator/commit/5ff883264120a9bbf81667be6eccf01b1753f06a))

- **config:** Refuse a project whose situation resolves to no profile ([74aac08](https://github.com/lucas-987/specwrit-orchestrator/commit/74aac080e458fdcb8336c0de08e475a6a6f70375))

- **config:** Compute the effective configuration of a project ([da13c7d](https://github.com/lucas-987/specwrit-orchestrator/commit/da13c7db01c8bcb0c780c561cd18f77a3c59a4b4))

- **core:** Translate tracker statuses to workflow states ([7f03999](https://github.com/lucas-987/specwrit-orchestrator/commit/7f0399999ff2a4335a436781fd58985fc8e3e9c6))

- **config:** Refuse a tracker mapping that is inconsistent in itself ([262202f](https://github.com/lucas-987/specwrit-orchestrator/commit/262202f42ee7e4f51cfae012d773fd9cb2c13cbe))

- **config:** Check the tracker mapping against the tracker ([6991bc4](https://github.com/lucas-987/specwrit-orchestrator/commit/6991bc421654426bdbdb78848843468123a86ad4))

- **config:** List the changes between two configurations ([652b457](https://github.com/lucas-987/specwrit-orchestrator/commit/652b4574b6e27c56492e8b1703a4903e6936413b))

- **config:** Reload the configuration, holding restart keys ([85bf174](https://github.com/lucas-987/specwrit-orchestrator/commit/85bf174991c66865c7062a5e603c373a3a506884))

- **cli:** Check a configuration file from the command line ([cab6277](https://github.com/lucas-987/specwrit-orchestrator/commit/cab6277eee5286c64f448fd0cab4a2117201e66f))

- Require the four session transitions beside finish ([f1856d1](https://github.com/lucas-987/specwrit-orchestrator/commit/f1856d1618a3e9b3e23af2738e65f2793e0023b8))

- Check the five transitions against the tracker's workflow ([524beb3](https://github.com/lucas-987/specwrit-orchestrator/commit/524beb3da3b10e4e4119bda931eb8336aa1f29bf))

- Describe a reconcile's observation and decision as core values ([6b24d76](https://github.com/lucas-987/specwrit-orchestrator/commit/6b24d768f4e285c0ff34270a62d771df91055a11))

- Give the decision core its own view of a project's configuration ([7152457](https://github.com/lucas-987/specwrit-orchestrator/commit/7152457a18e717c86d0fcc9b789b51052ed28551))

- **core:** Parse the outcome line strictly ([ba488f5](https://github.com/lucas-987/specwrit-orchestrator/commit/ba488f5d16f4423c026714df72c0570b65cec3a9))

- **core:** Compute a session's outcome from exit code and outcome line ([19cd98b](https://github.com/lucas-987/specwrit-orchestrator/commit/19cd98b660124bb537b2cd7f70c32957237f78a2))

- **core:** Say which rules stop a ticket and the order tickets start in ([37b0611](https://github.com/lucas-987/specwrit-orchestrator/commit/37b061188cf9432d5956d8d837234d47292b7e07))

- **core:** Decide the next ticket to start, and nothing when stopped ([d11411e](https://github.com/lucas-987/specwrit-orchestrator/commit/d11411eb4fa069aeb3a8efeed048e2ef2792f01d))

- **core:** Record a finished attempt's outcome and its tracker moves ([3ae31e9](https://github.com/lucas-987/specwrit-orchestrator/commit/3ae31e911353983ccc438dfa1c9a412f895876ab))

- **core:** Tell the operator when a ticket session delivers or asks ([ade4b6c](https://github.com/lucas-987/specwrit-orchestrator/commit/ade4b6ce37331325f955c45d54ef81f8fa621bc2))

- **core:** Hold a ticket whose retry budget is spent ([02eb7dc](https://github.com/lucas-987/specwrit-orchestrator/commit/02eb7dc8d49e9301d47ba80b28536dc007d95745))

- **core:** Resume a stopped or failed ticket after the retry backoff ([8d914d9](https://github.com/lucas-987/specwrit-orchestrator/commit/8d914d94c22734cc8924399bc5d1a5a0c4b952a2))

- **core:** Stop a session at its timeout and hold its ticket ([596abc8](https://github.com/lucas-987/specwrit-orchestrator/commit/596abc820c8a162d4dcbad698055cb30284fc332))

- **core:** Hold the ticket of a session the operator cancelled ([3c2681e](https://github.com/lucas-987/specwrit-orchestrator/commit/3c2681ed5c72cd70fd2a76aac3dcd3739cfb3416))

- **core:** Pause the project on a usage limit and resume without cost ([1e4f5e2](https://github.com/lucas-987/specwrit-orchestrator/commit/1e4f5e23ec979ea31d90d5b5d9d6b18e8b7476e3))

- **core:** Hold a ticket being worked by nobody the orchestrator knows ([7935c5b](https://github.com/lucas-987/specwrit-orchestrator/commit/7935c5b01be098e66a032328dc635c1bb745e964))

- **core:** Release a hold when the ticket moved in the tracker ([a795b9d](https://github.com/lucas-987/specwrit-orchestrator/commit/a795b9d18718774edf2d97ea9ca66da731f8dc9a))

- **core:** Ignore a ticket in an unknown status and report it once ([df1f05e](https://github.com/lucas-987/specwrit-orchestrator/commit/df1f05ed8427c96db38ed532fc1fb3ad40b3acbb))

- **core:** Finish the tickets once every pull request is merged ([b18be07](https://github.com/lucas-987/specwrit-orchestrator/commit/b18be07ba76711376247c711dbc93a6dfcdf1f68))

- **core:** Start the publishing session of a delivered milestone ([01bc6b0](https://github.com/lucas-987/specwrit-orchestrator/commit/01bc6b0a3e7401ed51250f0d2a95c71d81b49cdb))

- **core:** Comment the pull request links or hold a failed publishing ([f21fe1c](https://github.com/lucas-987/specwrit-orchestrator/commit/f21fe1c0b63819717da4fe10fcc8974c67991eff))

- **core:** Address requested changes one ticket at a time ([ce8cea0](https://github.com/lucas-987/specwrit-orchestrator/commit/ce8cea0adafd415f2ebf13d1773744a97946bfb5))

- **core:** End an attempt failed when a move or a step fails ([22d7a41](https://github.com/lucas-987/specwrit-orchestrator/commit/22d7a41e8a37a6523e4c802a1b8d7a5e9a8b4fb8))

- **core:** Re-apply a session's leftover tracker actions first ([62ee030](https://github.com/lucas-987/specwrit-orchestrator/commit/62ee03012e40f9c796e2340b914a0676dd49de82))

- **config:** Read the workflow with an awaited call, check it purely ([c475027](https://github.com/lucas-987/specwrit-orchestrator/commit/c475027d33621763aec81fb5aca73c34a8a84196))

- **core:** Read milestones and write moves and comments to the tracker ([ef4ad7a](https://github.com/lucas-987/specwrit-orchestrator/commit/ef4ad7a9537c3f2f7289db303d08b1b5a62ea497))

- **core:** Define the container engine protocol and its fake ([6589cc9](https://github.com/lucas-987/specwrit-orchestrator/commit/6589cc959b1c65c393429cd99053a1c1e1155a86))

- **core:** Define the code host, notifier, heartbeat, clock protocols ([6927c27](https://github.com/lucas-987/specwrit-orchestrator/commit/6927c277895195d991aa083593c4bd42bae41c1e))

- **core:** Define the store protocol and its fake ([023a0a7](https://github.com/lucas-987/specwrit-orchestrator/commit/023a0a7a01ea7d65252d90790fe0549b30a3bc28))

- **store:** Create the store file and its tables by numbered migrations ([fd4f067](https://github.com/lucas-987/specwrit-orchestrator/commit/fd4f067be68b26ac54ef7d2a75051f83e6026f58))

- **redaction:** Redact secrets and configured patterns from log records ([6920c29](https://github.com/lucas-987/specwrit-orchestrator/commit/6920c2943712d6d499eba11585cfc6624a33ab5f))

- **core:** Carry the run details in the attempt record ([1ca789c](https://github.com/lucas-987/specwrit-orchestrator/commit/1ca789ca200710af7c45937faa6bcd50700c5962))

- **core:** Let a pause carry its reason ([d5ca491](https://github.com/lucas-987/specwrit-orchestrator/commit/d5ca491e21acb90bd99aeeb7e7c8729f5452704a))

- **core:** Refuse an attempt that skips a number or doubles one ([d9da6cf](https://github.com/lucas-987/specwrit-orchestrator/commit/d9da6cf9183d5bc3e3a0a2af8b0986211e11a632))

- **store:** Keep attempts, holds and notifications in SQLite ([248d84f](https://github.com/lucas-987/specwrit-orchestrator/commit/248d84fb53ccc5c01bf6a414a186f3dcfa78f0bf))

- **http:** Compute backoff and Retry-After delays ([cee09c7](https://github.com/lucas-987/specwrit-orchestrator/commit/cee09c7add8adc3ac6c5a74b8fa93726f1335a74))

- **http:** Open a breaker after failed reconciles of a peer ([f65c1ad](https://github.com/lucas-987/specwrit-orchestrator/commit/f65c1ad1765438b9fc199d1a76faff3fad8d5914))

- **http:** Call a peer with timeouts, retried reads and a breaker ([632f5d4](https://github.com/lucas-987/specwrit-orchestrator/commit/632f5d4e836bf0e4a98c89da8ff22b66b253e5f6))

- **tracker:** Read the service account from the environment ([fadefb7](https://github.com/lucas-987/specwrit-orchestrator/commit/fadefb78c2d33faef8b844c12f0ac3a2cbc93792))

- **tracker:** Read a Jira project's workflow through the REST API ([1fe0b96](https://github.com/lucas-987/specwrit-orchestrator/commit/1fe0b9605f68b6bbe61ac33695affa295edd47f8))

- **tracker:** Scope the Jira adapter to the configured projects ([870b64b](https://github.com/lucas-987/specwrit-orchestrator/commit/870b64b99e204ade0fb2ac653ee6402f17978088))

- **tracker:** Read the active milestones of a Jira project ([0d637e7](https://github.com/lucas-987/specwrit-orchestrator/commit/0d637e75b822ebb63d6e5fd9e4c716e081400cb3))

- **tracker:** Add the read of one issue's state to the tracker port ([b6dadea](https://github.com/lucas-987/specwrit-orchestrator/commit/b6dadeaf51e8023a1fd496432dad78a2ca433de5))

- **http:** Tell a lost answer from a peer that answered ([180cb24](https://github.com/lucas-987/specwrit-orchestrator/commit/180cb24b5db68d2d43e1448d65455ac03772adf2))

- **tracker:** Make the orchestrator's moves and comments on Jira ([24146d1](https://github.com/lucas-987/specwrit-orchestrator/commit/24146d159bd323297fef31d818900ea45a8454ce))

- **codehost-github:** Read the pull request of a milestone branch ([9c47790](https://github.com/lucas-987/specwrit-orchestrator/commit/9c47790cd067f39b08bb3d09438959be8dc0aee6))

- **engine:** Carry the run options and read which containers run ([dc1519c](https://github.com/lucas-987/specwrit-orchestrator/commit/dc1519ca76a13b065c6f095a398b4df135c4c302))

- **engine-docker:** Drive the docker CLI and find containers by label ([3ad11d7](https://github.com/lucas-987/specwrit-orchestrator/commit/3ad11d74247caba7b6521e8992be7412e3eb7a23))

- **engine:** Carry the entrypoint, workdir and privilege of a container ([19e43aa](https://github.com/lucas-987/specwrit-orchestrator/commit/19e43aa118abef89efa691736fb306b3e2f29fdb))

- **engine-docker:** Build the sidecar and the foreground run arguments ([d1e8c97](https://github.com/lucas-987/specwrit-orchestrator/commit/d1e8c977d2fab7421090912b6f8c9235f99b6f3d))

- **engine-docker:** Run a container to its end and answer its exit code ([60504d6](https://github.com/lucas-987/specwrit-orchestrator/commit/60504d6c4a227c3d3bd05b0ea536a2a61df9fc9a))

- **sessions:** Specify the runner, sidecar and probe of an attempt ([ec47a2d](https://github.com/lucas-987/specwrit-orchestrator/commit/ec47a2d67620c5bfa6f95a1d92916a18d467d33b))

- **sessions:** Start the sidecar, wait for its probe, then the runner ([0f33586](https://github.com/lucas-987/specwrit-orchestrator/commit/0f335860192593d14aafbe9e3ff22f8504a6125d))

- **engine-docker:** Follow a container's output and wait for its end ([f0452bc](https://github.com/lucas-987/specwrit-orchestrator/commit/f0452bc1c2bddade4588d5cb6617f29004cbc284))

- **engine-docker:** Answer the output of a maintenance run ([9dbbfcd](https://github.com/lucas-987/specwrit-orchestrator/commit/9dbbfcd6fa2b8618e1f50f87c22a08c2ee8e08ac))

- **sessions:** Write the files kept for each attempt ([8addd66](https://github.com/lucas-987/specwrit-orchestrator/commit/8addd66eae10e942a82df2b01f638ca755f0a31c))

- **sessions:** Collect a finished runner then remove its containers ([f85876b](https://github.com/lucas-987/specwrit-orchestrator/commit/f85876b6390f6b81efb968e1317e0ed11750f726))

- **sessions:** Keep the output of a maintenance step in its log ([5fe24ba](https://github.com/lucas-987/specwrit-orchestrator/commit/5fe24bab0ef3947ae0c53b7f06718b650dcf8875))

- **observation:** Build the snapshot of a project from its peers ([e1e844d](https://github.com/lucas-987/specwrit-orchestrator/commit/e1e844df1e202218e081ac1f75a7a06abffca69b))

- **execution:** Act on a decision, keep a refused tracker move pending ([2a381a4](https://github.com/lucas-987/specwrit-orchestrator/commit/2a381a43e3ef16734caf4cd79ced38f01f6b6ed7))

- **sessions:** Build the container spec of a maintenance step ([2e708c9](https://github.com/lucas-987/specwrit-orchestrator/commit/2e708c9d945eb773f68e5ec5a05bcc06727a827d))

- **execution:** Stop a session's runner and record why ([0c3a7e4](https://github.com/lucas-987/specwrit-orchestrator/commit/0c3a7e49689b341441faea070413ed751ac470e8))

- **execution:** Prepare, start and follow a session from a decision ([bfd4bb7](https://github.com/lucas-987/specwrit-orchestrator/commit/bfd4bb74125612a5bf696ad85471a603741a1b4d))

- **config:** Add the move refusals before a ticket is held ([b519921](https://github.com/lucas-987/specwrit-orchestrator/commit/b5199210f42db286f84c1f4e4b7751a369489e6e))

- **store:** Count the refusals of a pending move ([b90955d](https://github.com/lucas-987/specwrit-orchestrator/commit/b90955d02f5d3833e762e8d6fec0826710ccca04))

- **tracker:** Tell a conflicting update from a refusal ([efad05a](https://github.com/lucas-987/specwrit-orchestrator/commit/efad05a4775ea2088c2e89a4be272181d079d529))

- **execution:** Count the refusals of a pending move ([ee4d260](https://github.com/lucas-987/specwrit-orchestrator/commit/ee4d260df8c3648a32018e8f21f487284cf2132d))

- **rules:** Hold a ticket whose pending move the tracker keeps refusing ([4d77529](https://github.com/lucas-987/specwrit-orchestrator/commit/4d775296dafce7a0bd752f8d07baba6afac41ce8))

- **config:** Add the comment refusals before a comment is dropped ([258ff2c](https://github.com/lucas-987/specwrit-orchestrator/commit/258ff2cec20a4be0bf6ded615ea473fd19757d9e))

- **store:** Count the refusals of a pending comment ([eb8f64a](https://github.com/lucas-987/specwrit-orchestrator/commit/eb8f64a63035470d41d3db890a3e47c7904d817a))

- **tracker:** Carry the status of a refused comment ([6ddcbd5](https://github.com/lucas-987/specwrit-orchestrator/commit/6ddcbd507266f333ef329fc1f360f62dfe1bb746))

- **rules:** Drop a comment the tracker keeps refusing ([ba550bb](https://github.com/lucas-987/specwrit-orchestrator/commit/ba550bb85d722d83762f13488d7521b523622ed3))

- **execution:** Count the refusals of a comment and log its drop ([0bc86b9](https://github.com/lucas-987/specwrit-orchestrator/commit/0bc86b95d5a995c0504981386ab5d100685dfd92))

- **config:** Read a project's runner and required containers ([9b81264](https://github.com/lucas-987/specwrit-orchestrator/commit/9b81264d90fce1251564c3c0c338cb365596d23d))

- **reconcile:** Digest the snapshot a decision was made from ([a20cf26](https://github.com/lucas-987/specwrit-orchestrator/commit/a20cf26e09cbed494873f89aca57a15cc3999c00))

- **cli:** Run one reconcile of a project from the command line ([7cd959a](https://github.com/lucas-987/specwrit-orchestrator/commit/7cd959ad94b32945c81bf80c210e283331be62c2))

- **api:** Write the maintenance API contract ([049fec0](https://github.com/lucas-987/specwrit-orchestrator/commit/049fec0ca070aa4783c160e8c90e4efd2c18ca8b))

- **logs:** Write the log as redacted JSON lines that follow a schema ([894715c](https://github.com/lucas-987/specwrit-orchestrator/commit/894715cc02cc4467f8dc4bcd5776be35b77e5f9a))

- **cli:** Install the JSON log in reconcile-once ([adcc54a](https://github.com/lucas-987/specwrit-orchestrator/commit/adcc54a2fafe6aee8b1b9b0a917a3156313bccaf))

- **store:** Add the attempt_metrics and build_run tables ([ff21a7c](https://github.com/lucas-987/specwrit-orchestrator/commit/ff21a7cccc01f12fe097fba725e7da9b569ac081))

- **store:** Write and read the metrics and builds of an attempt ([7fc12d8](https://github.com/lucas-987/specwrit-orchestrator/commit/7fc12d82b9bdd9ca71e1baa67c6b8296f284e464))

- **core:** Add tools, builds, windows and API time to the parsed output ([d821d8a](https://github.com/lucas-987/specwrit-orchestrator/commit/d821d8a05b29acd8fa99ac1ac09bb0ef1b26e050))

- **parsers:** Read the last result of a claude-stream-json session ([4b9079c](https://github.com/lucas-987/specwrit-orchestrator/commit/4b9079c927d3cd05cfe981daa70a5b5fd0b33da1))

- **parsers:** Read tools, builds, rate limits and unreadable lines ([1bfdcf9](https://github.com/lucas-987/specwrit-orchestrator/commit/1bfdcf9ea4e402d73c3439dcd05a617c938455fd))

- **parsers:** Add the plain parser and the registry by output format ([5b88418](https://github.com/lucas-987/specwrit-orchestrator/commit/5b88418a02eafedab5e9561a5a94d0d5a5669bc3))

- **engine:** Read a runner exit from a docker event line ([65f4045](https://github.com/lucas-987/specwrit-orchestrator/commit/65f4045a777a5eaff153ccac3c0bc096f7698591))

- **engine:** Resume a follow from a timestamp and stream runner exits ([657de24](https://github.com/lucas-987/specwrit-orchestrator/commit/657de24afcb3906a441b0dc07b4d35093425b6dc))

- **store:** Keep the usage limit of an attempt across a reopen ([786ac61](https://github.com/lucas-987/specwrit-orchestrator/commit/786ac61077707994f059cf58ce44f6a75627371b))

- **sessions:** Write parsed.json and read the captured output back ([aaa9f2c](https://github.com/lucas-987/specwrit-orchestrator/commit/aaa9f2c82d903c579629e55bf22fe3281150bb0d))

- **sessions:** Measure an attempt from its output and its transitions ([db62e2c](https://github.com/lucas-987/specwrit-orchestrator/commit/db62e2cbc8df2707e5c2e7b9096db5926bf1ad6d))

- **sessions:** Parse and measure a session when it is collected ([d520bc3](https://github.com/lucas-987/specwrit-orchestrator/commit/d520bc332fb0990b8717c1aea1e07fe269ae44f0))

- **sessions:** Report how long the sidecar took to be ready ([260ad66](https://github.com/lucas-987/specwrit-orchestrator/commit/260ad662603d2c34e0e99a788ac01b7743082df1))

- **execution:** Hand the sidecar readiness duration to the collection ([85ea3e8](https://github.com/lucas-987/specwrit-orchestrator/commit/85ea3e88e143fb56dd7dcfcd4659cb8baa53b053))

- **execution:** Record the outcome of an attempt as a transition ([fb94ad4](https://github.com/lucas-987/specwrit-orchestrator/commit/fb94ad4faaac0dc23bde92a1f8691593bf6205b1))

- **sessions:** Store the queue wait of a ticket with the metrics ([ee8aa4f](https://github.com/lucas-987/specwrit-orchestrator/commit/ee8aa4ffa4cfa94f3c6d1b8ec7d68920cf448290))

- **execution:** Act in shadow mode ([153bd01](https://github.com/lucas-987/specwrit-orchestrator/commit/153bd01bf7788ba630a74bccaa3eaf082e67d8dd))

- **store:** Write the audit log of configuration reloads ([11361f0](https://github.com/lucas-987/specwrit-orchestrator/commit/11361f04462bfb21dd046f30240ade0bc642c576))

- **daemon:** Schedule each project by interval and jitter ([158d859](https://github.com/lucas-987/specwrit-orchestrator/commit/158d859c7a19eeb5c0917a1f121996f0e706a983))

- **daemon:** Remember since when each ticket has been eligible ([ed70356](https://github.com/lucas-987/specwrit-orchestrator/commit/ed70356e4d7199847eaba4f57c8276dcb89ec747))

- **daemon:** Notify the service manager ([3945c84](https://github.com/lucas-987/specwrit-orchestrator/commit/3945c8409973c32dfe5d53ee2592cf8dbc285d34))

- **daemon:** Reconcile every enabled project in one loop ([336d597](https://github.com/lucas-987/specwrit-orchestrator/commit/336d5977ae2a5099484027d78af22668218c6e21))

- **logs:** Add the events of the daemon to the log schema ([99afcff](https://github.com/lucas-987/specwrit-orchestrator/commit/99afcff8eb5f84eba9b5176712b5c4d3e7c7b016))

- **cli:** Add orchestrator run to start the daemon ([dd9e2e3](https://github.com/lucas-987/specwrit-orchestrator/commit/dd9e2e34774035c25eb987398969675c572cb380))

- **engine:** List the image of each container ([a3be215](https://github.com/lucas-987/specwrit-orchestrator/commit/a3be215fe8e96db02423422401bd730effc5ea23))

- **store:** Save an attempt rebuilt from a container's labels ([c40f1d0](https://github.com/lucas-987/specwrit-orchestrator/commit/c40f1d08f4b0936c22dbf1ed5d92197aeada8d63))

- **sessions:** Resume the follow after the last line kept ([505ec5d](https://github.com/lucas-987/specwrit-orchestrator/commit/505ec5d9696c65536f656765ddd8ad5b9dc91dc8))

- **execution:** Plan the adoption of the containers found at start ([95310fe](https://github.com/lucas-987/specwrit-orchestrator/commit/95310fe258c05f5af5ffc1c505eeae1e702d0349))

- **execution:** Adopt the sessions a stopped daemon left behind ([2415416](https://github.com/lucas-987/specwrit-orchestrator/commit/24154169f7e75739eac5bfcb00d358843d64b477))

- **daemon:** Adopt the running sessions before READY=1 ([52c76c3](https://github.com/lucas-987/specwrit-orchestrator/commit/52c76c31d5b6928464749369c884e038b538182b))

- **core:** Stop publishing and finishing while the code host is unknown ([0289c9c](https://github.com/lucas-987/specwrit-orchestrator/commit/0289c9cfe78d540a7ea5e48d5f1fa2555163c3af))

- **observation:** Keep observing when the code host does not answer ([5b50626](https://github.com/lucas-987/specwrit-orchestrator/commit/5b5062606087c4cd003966223269035e4bdfa5f4))

- **daemon:** Count the consecutive failed reconciles of each project ([922ab95](https://github.com/lucas-987/specwrit-orchestrator/commit/922ab957a56a601b3dcaf9826d31c733fddf4b1a))

- **daemon:** Degrade a project while a peer is down and recover it ([2aa998b](https://github.com/lucas-987/specwrit-orchestrator/commit/2aa998b74886bb6a22cdd3ad847b1a38febf922c))

- **api:** Serve maintenance health over a unix socket ([400ba14](https://github.com/lucas-987/specwrit-orchestrator/commit/400ba14e65d7953d2044b9bc3dd8275ef29aeb89))

- **api:** List each project with what holds it back ([a3559c8](https://github.com/lucas-987/specwrit-orchestrator/commit/a3559c8a70d42f5e06c2a7a0a4e11ce87b9b949c))

- **api:** Pause a project on the operator's request ([e3a4e8c](https://github.com/lucas-987/specwrit-orchestrator/commit/e3a4e8c067b3d0e8bfe79f29f60fbbdf08f3dca6))

- **api:** Resume a project on the operator's request ([9e198b5](https://github.com/lucas-987/specwrit-orchestrator/commit/9e198b5e929801819da250b43e5c2c3c2fac6874))

- **api:** Read and turn the kill switch on or off ([5ab9cbc](https://github.com/lucas-987/specwrit-orchestrator/commit/5ab9cbce754ae384d15ee30ce4637e2b9dca6720))

- **api:** Release a held ticket on the operator's request ([6c544eb](https://github.com/lucas-987/specwrit-orchestrator/commit/6c544eb24549aa63f2e98c42ada3240c80c95b6f))

- **api:** Stop a running session on the operator's request ([4943c27](https://github.com/lucas-987/specwrit-orchestrator/commit/4943c27534422a321f043e49e240ee411ca71bd3))

- **daemon:** Answer the actions still waiting when the daemon stops ([9ae3f3f](https://github.com/lucas-987/specwrit-orchestrator/commit/9ae3f3f7979fc785f0fe2c6ee9148047a8be2572))

- **store:** Keep the time of the last release of a ticket ([e92294e](https://github.com/lucas-987/specwrit-orchestrator/commit/e92294e23be4bcc8a604f3b5af0efedffc73c109))

- **core:** Give a released ticket a fresh retry budget ([b7d9ecf](https://github.com/lucas-987/specwrit-orchestrator/commit/b7d9ecf3d1b7564ce9d26e3a7a865ba2f1c8bcba))

- **api:** Resume a ticket the operator released ([e446039](https://github.com/lucas-987/specwrit-orchestrator/commit/e446039d7adb58dc7f9d44d9488c88cd0f481578))

- **api:** Keep the recent reconcile requests in memory ([17c963e](https://github.com/lucas-987/specwrit-orchestrator/commit/17c963e9c72fa5e4dbd1014e3665280ae346c625))

- **daemon:** End a reconcile without rescheduling the project ([f767da4](https://github.com/lucas-987/specwrit-orchestrator/commit/f767da4a1aba60f6700adeefe34f856622f3db29))

- **api:** Queue a reconcile on request and read its result ([0f754e5](https://github.com/lucas-987/specwrit-orchestrator/commit/0f754e511aff59db7ec9da6fd5680cf240bc27e8))

- **tracker:** Read the status history of a ticket ([a417485](https://github.com/lucas-987/specwrit-orchestrator/commit/a417485416d77c9eee0bb9adb61a9db4df27bd4f))

- **core:** Total the figures attempts reported and count the others ([231d343](https://github.com/lucas-987/specwrit-orchestrator/commit/231d343c2e26ec8ae54baa7f2c2e74127d6bc0c6))

- **core:** Compute the flow metrics of a ticket from its history ([1e06777](https://github.com/lucas-987/specwrit-orchestrator/commit/1e0677790c0e2555a4dd37e7ace51da2393131f0))

- **core:** Sum the usage of a set of attempts ([0f849d1](https://github.com/lucas-987/specwrit-orchestrator/commit/0f849d1c813186cd40b7a012eb82379d3b1adcdf))

- **core:** Aggregate the attempts and history of a ticket ([d45e30e](https://github.com/lucas-987/specwrit-orchestrator/commit/d45e30e2baf3d2b686160e3b79697124b11c3043))

- **core:** Aggregate the attempts and histories of a milestone ([381fa08](https://github.com/lucas-987/specwrit-orchestrator/commit/381fa08704b82f12818a7ba8cef58cd8ecf646dc))

- **core:** Aggregate the attempts of a period per day and week ([7d7e498](https://github.com/lucas-987/specwrit-orchestrator/commit/7d7e49829793e2b0676ba655c512ca3ddad7df0c))

- **api:** Serve metrics for tickets, milestones and periods ([d50d902](https://github.com/lucas-987/specwrit-orchestrator/commit/d50d9022109ec82d27af01d57b51bdb16ccf1ccb))

- **tracker:** Record the workflow reads of an administrator ([557dfe3](https://github.com/lucas-987/specwrit-orchestrator/commit/557dfe32343cfdf00d7b32974c313ad2f846be64))

### Fixed

- **core:** Refuse a carriage return anywhere in the outcome line ([18979f7](https://github.com/lucas-987/specwrit-orchestrator/commit/18979f7eb8562c2fd0624f66dfcf0cf8711db955))

- **core:** Show the delivery wall time past a day as h:mm:ss ([5f02a9f](https://github.com/lucas-987/specwrit-orchestrator/commit/5f02a9fd9dc8af22a19c133dda976764d74ed416))

- **core:** Let a held review round block every other round ([eb25f5a](https://github.com/lucas-987/specwrit-orchestrator/commit/eb25f5a708fd817aa7de72b3889009282d869dd1))

- **core:** Cut a preparation at the first failing step ([609a989](https://github.com/lucas-987/specwrit-orchestrator/commit/609a9892d9519b54dcc285db21440f3169e429bd))

- **core:** Resume a ticket only while its milestone has no live session ([6d9948c](https://github.com/lucas-987/specwrit-orchestrator/commit/6d9948c89440b1e7fb637b236f252755de5a5918))

- **core:** Leave out an interrupted review round outside the order ([bc73a2e](https://github.com/lucas-987/specwrit-orchestrator/commit/bc73a2e375a5f60bd707fcbce778ae4d8c8f9ecf))

- **core:** Refuse an attempt whose ticket does not fit its situation ([69b1bf0](https://github.com/lucas-987/specwrit-orchestrator/commit/69b1bf0c3269e2decea6b6ecb1a29e5619d26845))

- **core:** Deliver a publication only when its pull requests are linked ([962a19e](https://github.com/lucas-987/specwrit-orchestrator/commit/962a19e942799c5927b54b187ebdc2dd8bd7c4f9))

- **config:** Say in a sentence which project is unknown ([238050f](https://github.com/lucas-987/specwrit-orchestrator/commit/238050f2cc9f0e07037d0014b47cb604c884252f))

- **store:** Refuse unusable stores clearly and name schema constraints ([dc34958](https://github.com/lucas-987/specwrit-orchestrator/commit/dc34958cecc43f692e9762f67ccf149496a3fa29))

- **redaction:** Walk config sequences and tighten the tests ([213390c](https://github.com/lucas-987/specwrit-orchestrator/commit/213390cbbfef77ded1993a78b20239379f15c904))

- **http:** Refuse a call outside a reconcile while the breaker is open ([7f2a6d1](https://github.com/lucas-987/specwrit-orchestrator/commit/7f2a6d1bf8d21e6bacb5438767bf5aae1f8cb7ba))

- **tracker:** Report a Jira answer the adapter cannot read ([125cd3f](https://github.com/lucas-987/specwrit-orchestrator/commit/125cd3f76c160006e2f1da5a49ceb0266a768431))

- **tracker:** Report the status of any Jira refusal ([15b4680](https://github.com/lucas-987/specwrit-orchestrator/commit/15b46806017815f09b9cdc4461392952e86525cf))

- **tracker:** Prove the JQL types and the auto rule, dedupe blockers ([5bc9246](https://github.com/lucas-987/specwrit-orchestrator/commit/5bc9246ebff1bd1e06ac20d29c4d9ebc7f6b2a2e))

- **tracker:** Split a comment only on line breaks and test the writes ([03621d6](https://github.com/lucas-987/specwrit-orchestrator/commit/03621d625fdbf90a43d6f05ba901c56aabe78d7b))

- **codehost-github:** Cap the paging, quote the path, validate entries ([e029a95](https://github.com/lucas-987/specwrit-orchestrator/commit/e029a950b4155fb32d939d1e90a035e5900f3535))

- **codehost-github:** Refuse a boolean as a pull request number ([c4e448e](https://github.com/lucas-987/specwrit-orchestrator/commit/c4e448ea81ef0656ced6986876b4019b914aa119))

- **engine-docker:** Keep environment values out of the call log ([f58a24e](https://github.com/lucas-987/specwrit-orchestrator/commit/f58a24ecc67785824ee245d976a2c34594fc6300))

- **store:** Accept an audit row without a body on every SQLite version ([3d7710e](https://github.com/lucas-987/specwrit-orchestrator/commit/3d7710e0b9a7b5392e38c26be96d4ab89bca4dc1))

- **sessions:** Remove the sidecar of a cancelled start ([d281633](https://github.com/lucas-987/specwrit-orchestrator/commit/d281633f2dabadcec1bc707e245c5744fb820362))

- **sessions:** Keep the failed result when the sidecar removal fails ([4301dab](https://github.com/lucas-987/specwrit-orchestrator/commit/4301dabb7b96290dc3f225f28badb49d75f27e93))

- **engine:** Treat Docker 29 unreachable wording as EngineUnavailable ([a413f5d](https://github.com/lucas-987/specwrit-orchestrator/commit/a413f5d32763f0abcc82fe81d4b0720e1cbeb4f2))

- **engine-docker:** Do not fail on killing a program that already ended ([c5cc02a](https://github.com/lucas-987/specwrit-orchestrator/commit/c5cc02a19df1b5f82c0d8531e6da8375e9281852))

- **sessions:** Stop the sidecar even when the runner cannot be removed ([b6f4676](https://github.com/lucas-987/specwrit-orchestrator/commit/b6f467673d4d18acfa8128108aadf666edbaba0b))

- **sessions:** Log a dropped removal error, refuse bad wait output ([86b2bb7](https://github.com/lucas-987/specwrit-orchestrator/commit/86b2bb7e7544d012f73c9d4b57194f60593622f7))

- **observation:** Name the reason a peer did not answer ([f04cd18](https://github.com/lucas-987/specwrit-orchestrator/commit/f04cd186c6b4c56b9289f589af1614cb5f342ded))

- **execution:** Log a superseded drop only when it dropped something ([f193061](https://github.com/lucas-987/specwrit-orchestrator/commit/f1930618e8751216c220a8c8c195503f218682ee))

- **sessions:** Keep the stop cause when a stopped session is collected ([2d6eccd](https://github.com/lucas-987/specwrit-orchestrator/commit/2d6eccd4e9ca15e0b18e510d4a0fc7b923abaa74))

- **store:** Find a pending move stored without a refusal count ([5e20e68](https://github.com/lucas-987/specwrit-orchestrator/commit/5e20e689d5fb2dc4be08154e56e6eb8dd864863c))

- **reconcile:** Exit 1 with a message when the tracker forgets a ticket ([404ee13](https://github.com/lucas-987/specwrit-orchestrator/commit/404ee132d70179ff07c52cbddfaaf48163e02f61))

- **codehost-github:** End the listing on the Link header ([82374ea](https://github.com/lucas-987/specwrit-orchestrator/commit/82374eacfd1e35fd227f2d388673141aefd2bc75))

- **tracker:** Leave transitions unchecked when Jira withholds them ([eb4ad6e](https://github.com/lucas-987/specwrit-orchestrator/commit/eb4ad6e589d782f86010df8ed0b2bb5be3fed678))

- **api:** Tighten the ticket and state types of the contract ([192d70d](https://github.com/lucas-987/specwrit-orchestrator/commit/192d70d31575fabc11525c60517fa53c69e5119f))

- **logs:** Redact field names, accept mapping arguments in log lines ([cfba5b0](https://github.com/lucas-987/specwrit-orchestrator/commit/cfba5b00904bc8a8260229e378be092e1c8d9c22))

- **logs:** Keep the event name and the first of colliding field names ([da96e01](https://github.com/lucas-987/specwrit-orchestrator/commit/da96e01f36f2b9866c11130c2984c257dad399ee))

- **engine:** Read an unreachable engine out of the exit stream ([469d2cc](https://github.com/lucas-987/specwrit-orchestrator/commit/469d2ccaa1f07d00a98e6f2a8897585419fde418))

- **engine:** Report any failure of the exit stream as unavailable ([1d974b1](https://github.com/lucas-987/specwrit-orchestrator/commit/1d974b19c2b5838bc2508381f4052b1eeafd598a))

- **sessions:** Store the metrics before the attempt moves to collecting ([8acfef7](https://github.com/lucas-987/specwrit-orchestrator/commit/8acfef7d967516231b8d49080bf82c9f679d878d))

- **sessions:** Remove the unreachable branch of the collector ([614cae0](https://github.com/lucas-987/specwrit-orchestrator/commit/614cae053c4664432791bbbb53f30ee1efaff077))

- **daemon:** Preserve command and reconcile lifecycle boundaries ([344ebda](https://github.com/lucas-987/specwrit-orchestrator/commit/344ebdaa94b23ed31181a0f4df090a7b432d9a7d))

- **execution:** Leave alone a runner whose record cannot be rebuilt ([70b4050](https://github.com/lucas-987/specwrit-orchestrator/commit/70b4050bd5ffcd506de37919b1774ff4c7ab1a1e))

- **core:** Defer publication outcomes while the code host is unknown ([a39755b](https://github.com/lucas-987/specwrit-orchestrator/commit/a39755bd192bec3258749ca806bea4c52d1eb3b5))

- **daemon:** Settle waiting actions when signal handlers fail to install ([a64df45](https://github.com/lucas-987/specwrit-orchestrator/commit/a64df45fd3e104844d1cb487e68d0351c2b6dc56))

- **core:** Read the time spent waiting for the human of an empty history ([2f654a2](https://github.com/lucas-987/specwrit-orchestrator/commit/2f654a26716b1f7839390cd02e427dc1854ed80c))

- Confirm tracker transitions before resuming sessions ([3a45add](https://github.com/lucas-987/specwrit-orchestrator/commit/3a45addc64683b20953cb2e21df86cffb1a2ede3))

- Satisfy pinned mypy checks ([b8e9a5c](https://github.com/lucas-987/specwrit-orchestrator/commit/b8e9a5cfe26c9f15830de49700545d2fceb26375))

### Performance

- **api:** Read and validate the contract once per process ([7a2b775](https://github.com/lucas-987/specwrit-orchestrator/commit/7a2b775cd8c1fbcd1fb80203127ef79550d25a6e))

