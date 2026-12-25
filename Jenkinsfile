pipeline {
    agent any

    triggers {
        githubPush()
    }

    options {
        timeout(time: 30, unit: 'MINUTES')
        // One deploy at a time: overlapping builds race on `git fetch` in the same
        // host checkouts ("cannot lock ref 'refs/remotes/origin/master'", build #124)
        // and on `docker compose up`. A new trigger waits for the running build, and
        // Jenkins folds further triggers into the one queued build. Not abortPrevious:
        // killing a deploy halfway is worse than waiting for it.
        disableConcurrentBuilds()
    }

    environment {
        JUUL_HOST = '172.18.0.1'
        JUUL_USER = 'root'
        JUUL_DEPLOY_DIR = '/opt/server'

        CHERRYBLOSSOM_HOST = 'cherryblossom'
        CHERRYBLOSSOM_USER = 'khayyam'
        CHERRYBLOSSOM_ROOT_USER = 'root'
        CHERRYBLOSSOM_DEPLOY_DIR = '/home/khayyam/server'

        CARBON_HOST = 'carbon'
        CARBON_USER = 'khayyam'
        CARBON_DEPLOY_DIR = '/home/khayyam/server'

        SSH_OPTS = '-o StrictHostKeyChecking=no -o ConnectTimeout=10'
    }

    stages {
        stage('Pull') {
            parallel {
                stage('Pull juul') {
                    steps {
                        sshagent(credentials: ['server-deploy-key']) {
                            sh """
                                ssh ${SSH_OPTS} ${JUUL_USER}@${JUUL_HOST} '
                                    git -C ${JUUL_DEPLOY_DIR} fetch origin &&
                                    git -C ${JUUL_DEPLOY_DIR} reset --hard origin/master
                                '
                            """
                        }
                    }
                }
                stage('Pull cherryblossom') {
                    steps {
                        sshagent(credentials: ['server-deploy-key']) {
                            sh """
                                ssh ${SSH_OPTS} ${CHERRYBLOSSOM_USER}@${CHERRYBLOSSOM_HOST} '
                                    GIT_SSH_COMMAND="ssh -i ~/.ssh/server-deploy-key" git -C ${CHERRYBLOSSOM_DEPLOY_DIR} fetch origin &&
                                    GIT_SSH_COMMAND="ssh -i ~/.ssh/server-deploy-key" git -C ${CHERRYBLOSSOM_DEPLOY_DIR} reset --hard origin/master
                                '
                            """
                        }
                    }
                }
            }
        }

        stage('Deploy') {
            parallel {
                stage('Deploy juul') {
                    steps {
                        sshagent(credentials: ['server-deploy-key']) {
                            sh """
                                ssh ${SSH_OPTS} ${JUUL_USER}@${JUUL_HOST} '
                                    cd ${JUUL_DEPLOY_DIR}/juul &&
                                    # Jenkins is a service in this very compose project, so a bare
                                    # "compose up" recreates the container running this pipeline and
                                    # kills the deploy midway — leaving every remaining service in
                                    # Created and never started. Deploy everything except jenkins;
                                    # the Update Jenkins stage restarts it detached at the end.
                                    # --no-deps keeps jenkins from being pulled back in as a
                                    # depends_on target of proxy and recreated anyway.
                                    SERVICES=\$(docker compose config --services | grep -vx jenkins | tr "\\n" " ") &&
                                    if docker compose up -d --dry-run 2>&1 | grep -q "tailscale.*Recreate"; then
                                        echo "Tailscale will be recreated — force-recreating proxy too..."
                                        docker compose up -d --remove-orphans --no-deps \$SERVICES &&
                                        docker compose up -d --force-recreate proxy
                                    else
                                        docker compose up -d --remove-orphans --no-deps \$SERVICES
                                    fi
                                '
                            """
                        }
                    }
                }
                stage('Deploy cherryblossom') {
                    steps {
                        sshagent(credentials: ['server-deploy-key']) {
                            sh """
                                ssh ${SSH_OPTS} ${CHERRYBLOSSOM_USER}@${CHERRYBLOSSOM_HOST} '
                                    cd ${CHERRYBLOSSOM_DEPLOY_DIR}/cherryblossom &&
                                    if docker compose up -d --dry-run 2>&1 | grep -q "gluetun.*Recreate"; then
                                        echo "Gluetun will be recreated — removing containers sharing its namespace..."
                                        # Every service with network_mode: container:gluetun must be listed here;
                                        # compose will not recreate one left pinned to the old gluetun netns.
                                        docker rm -f transmission cherryblossom-prowlarr-1 cherryblossom-flaresolverr-1 shelfmark 2>/dev/null || true
                                    fi &&
                                    docker compose up -d --remove-orphans
                                '
                            """
                        }
                    }
                }
                stage('Deploy carbon') {
                    steps {
                        // carbon is a workstation whose GPU is a Thunderbolt eGPU, not an
                        // always-on server. When it is offline this marks the build UNSTABLE
                        // instead of failing it, so juul and cherryblossom still deploy. Pull
                        // and deploy share one stage for the same reason: a failed pull in
                        // the Pull stage would stop every node's deploy.
                        catchError(buildResult: 'UNSTABLE', stageResult: 'FAILURE') {
                            sshagent(credentials: ['server-deploy-key']) {
                                sh """
                                    ssh ${SSH_OPTS} ${CARBON_USER}@${CARBON_HOST} '
                                        git -C ${CARBON_DEPLOY_DIR} fetch origin &&
                                        git -C ${CARBON_DEPLOY_DIR} reset --hard origin/master &&
                                        cd ${CARBON_DEPLOY_DIR}/carbon &&
                                        # Docker would create missing bind-mount sources as root,
                                        # locking the hermes user (uid 1000) out of its home.
                                        mkdir -p hermes/home hermes/workspace &&
                                        docker compose up -d --remove-orphans &&
                                        # serve.json is a single-file bind mount: the reset swaps its
                                        # inode and a running sidecar keeps reading the old file.
                                        if ! docker compose exec -T tailscale cat /config/serve.json | cmp -s - tailscale-serve.json; then
                                            echo "tailscale-serve.json changed, recreating the sidecar..."
                                            docker compose up -d --force-recreate tailscale
                                        fi
                                    '
                                """
                            }
                        }
                    }
                }
            }
        }

        stage('Post-deploy') {
            parallel {
                stage('MOTD juul') {
                    steps {
                        sshagent(credentials: ['server-deploy-key']) {
                            sh """
                                ssh ${SSH_OPTS} ${JUUL_USER}@${JUUL_HOST} '
                                    cp ${JUUL_DEPLOY_DIR}/juul/motd.sh /etc/update-motd.d/01-juul &&
                                    chmod 755 /etc/update-motd.d/01-juul &&
                                    rm -f /etc/update-motd.d/juul-art.txt
                                '
                            """
                        }
                    }
                }
                stage('MOTD cherryblossom') {
                    steps {
                        sshagent(credentials: ['server-deploy-key']) {
                            sh """
                                ssh ${SSH_OPTS} ${CHERRYBLOSSOM_ROOT_USER}@${CHERRYBLOSSOM_HOST} '
                                    cp ${CHERRYBLOSSOM_DEPLOY_DIR}/cherryblossom/motd.sh /etc/profile.d/motd.sh &&
                                    chmod 755 /etc/profile.d/motd.sh
                                '
                            """
                        }
                    }
                }
            }
        }

        stage('Update Jenkins') {
            steps {
                sshagent(credentials: ['server-deploy-key']) {
                    sh """
                        ssh ${SSH_OPTS} ${JUUL_USER}@${JUUL_HOST} '
                            cd ${JUUL_DEPLOY_DIR}/juul &&
                            NEEDS_UPDATE=\$(docker compose up -d --dry-run jenkins 2>&1 | grep -c "Recreate\\|Creating" || true)
                            PLUGINS_OUT=\$(bash ${JUUL_DEPLOY_DIR}/juul/jenkins-update-plugins.sh)
                            echo "\$PLUGINS_OUT"
                            PLUGINS_UPDATED=\$(echo "\$PLUGINS_OUT" | grep -Fxc "JENKINS_PLUGINS_UPDATED=1" || true)
                            if [ "\$NEEDS_UPDATE" -gt 0 ]; then
                                echo "Jenkins config changed — scheduling recreate in 10s..."
                                nohup sh -c "sleep 10 && cd ${JUUL_DEPLOY_DIR}/juul && docker compose up -d jenkins" </dev/null >/tmp/jenkins-update.log 2>&1 &
                                echo "Scheduled. Jenkins will restart momentarily."
                            elif [ "\$PLUGINS_UPDATED" -gt 0 ]; then
                                echo "Jenkins plugins updated — scheduling restart in 10s..."
                                nohup sh -c "sleep 10 && cd ${JUUL_DEPLOY_DIR}/juul && docker compose restart jenkins" </dev/null >/tmp/jenkins-update.log 2>&1 &
                                echo "Scheduled. Jenkins will restart momentarily."
                            else
                                echo "Jenkins config and plugins unchanged — no restart needed."
                            fi
                        '
                    """
                }
            }
        }
    }

    post {
        failure {
            echo 'Deployment failed — check stage logs for details.'
        }
        unstable {
            echo 'juul and cherryblossom deployed; carbon did not (offline or failed) — check its stage.'
        }
        success {
            echo 'All nodes updated successfully.'
        }
    }
}
