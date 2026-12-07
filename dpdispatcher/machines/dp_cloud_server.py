"""Implement the legacy Bohrium cloud-service batch backend."""

import copy
import os
import shutil
import time
import uuid
import warnings
from typing import TYPE_CHECKING, Any

from dpdispatcher.dlog import dlog
from dpdispatcher.machine import Machine
from dpdispatcher.utils.dpcloudserver import Client, zip_file
from dpdispatcher.utils.dpcloudserver.config import ALI_OSS_BUCKET_URL
from dpdispatcher.utils.job_status import JobStatus
from dpdispatcher.utils.utils import customized_script_header_template

if TYPE_CHECKING:
    from dpdispatcher.base_context import BaseContext
    from dpdispatcher.submission import Job, Submission

shell_script_header_template = """
#!/bin/bash -l
"""


class Bohrium(Machine):
    """Submit jobs through the legacy Bohrium API and object storage."""

    alias = ("Lebesgue", "DpCloudServer")

    def __init__(self, context: "BaseContext", **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(context=context, **kwargs)
        self.context = context
        # The API payload contains mutable nested collections, especially
        # ``job_resources``. Keep the caller's profile independent from the
        # machine and from each per-job submission payload.
        self.input_data = copy.deepcopy(context.remote_profile["input_data"])
        self.api_version = 2
        if "api_version" in self.input_data:
            self.api_version = self.input_data.get("api_version", 2)
        if "lebesgue_version" in self.input_data:
            self.api_version = self.input_data.get("lebesgue_version", 2)
        self.grouped = self.input_data.get("grouped", False)
        email = context.remote_profile.get("email", None)
        phone = context.remote_profile.get("phone", None)
        username = context.remote_profile.get("username", None)
        password = context.remote_profile.get("password", None)
        self.ignore_exit_code = context.remote_profile.get("ignore_exit_code", True)

        ticket = os.environ.get("BOHR_TICKET", None)
        if ticket:
            self.api = Client(ticket=ticket)
            self.group_id = None
            return

        if email is None and username is not None:
            raise DeprecationWarning(
                "username is no longer support in current version, "
                "please consider use email instead of username."
            )
        if email is None and phone is None:
            raise ValueError(
                "can not find email/phone number in remote_profile, please check your machine file."
            )

        if password is None:
            raise ValueError(
                "can not find password in remote_profile, please check your machine file."
            )
        if self.api_version == 1:
            raise DeprecationWarning(
                "api version 1 is deprecated. Use version 2 instead."
            )

        account = email
        if email is None:
            account = phone
        self.api = Client(account, password)

        self.group_id = None

    def gen_script(self, job: "Job") -> str:
        """Generate a job script with the common machine implementation."""
        return super().gen_script(job)

    def gen_script_header(self, job: "Job") -> str:
        resources = job.resources
        if (
            resources["strategy"].get("customized_script_header_template_file")
            is not None
        ):
            shell_script_header = customized_script_header_template(
                resources["strategy"]["customized_script_header_template_file"],
                resources,
            )
        else:
            shell_script_header = shell_script_header_template
        return shell_script_header

    def gen_local_script(self, job: "Job") -> str:
        script_str = self.gen_script(job)
        script_file_name = job.script_file_name
        self.context.write_local_file(fname=script_file_name, write_str=script_str)
        script_run_str = self.gen_script_command(job)
        script_run_file_name = f"{job.script_file_name}.run"
        self.context.write_local_file(
            fname=script_run_file_name, write_str=script_run_str
        )
        return script_file_name

    def _gen_backward_files_list(self, job: "Job") -> list[str]:
        result_file_list = []
        # result_file_list.extend(job.backward_common_files)
        for task in job.job_task_list:
            result_file_list.extend(
                [os.path.join(task.task_work_path, b_f) for b_f in task.backward_files]
            )
        result_file_list.append(job.job_hash + "_last_err_file")
        result_file_list = list(set(result_file_list))
        return result_file_list

    def _gen_oss_path(self, job: "Job", zip_filename: str) -> str:
        if hasattr(job, "upload_path") and job.upload_path:
            return job.upload_path
        else:
            program_id = self.context.remote_profile.get("program_id")
            program_id = self.context.remote_profile.get("project_id", program_id)
            if program_id is None:
                dlog.info(
                    "can not find program id in remote profile, upload to default program id."
                )
                program_id = 0
            uid = uuid.uuid4()
            path = os.path.join("program", str(program_id), str(uid), zip_filename)
            setattr(job, "upload_path", path)
            return path

    def do_submit(self, job: "Job") -> str:
        self.gen_local_script(job)
        zip_filename = job.job_hash + ".zip"
        # oss_task_zip = 'indicate/' + job.job_hash + '/' + zip_filename
        oss_task_zip = self._gen_oss_path(job, zip_filename)
        job_resources = ALI_OSS_BUCKET_URL + oss_task_zip
        # Each job must receive its own nested lists; a shallow copy would
        # append this job's OSS URL to every previously submitted job.
        input_data = copy.deepcopy(self.input_data)

        if not input_data.get("job_resources"):
            input_data["job_resources"] = []
        input_data["job_resources"].append(job_resources)
        input_data["command"] = f"bash {job.script_file_name}"
        if not input_data.get("backward_files"):
            input_data["backward_files"] = self._gen_backward_files_list(job)
        else:
            input_data["backward_files"] = list(input_data["backward_files"])
            error_file = job.job_hash + "_last_err_file"
            if error_file not in input_data["backward_files"]:
                input_data["backward_files"].append(error_file)
        first_outlog = job.job_task_list[0].outlog
        if first_outlog is not None:
            input_data["logFiles"] = os.path.join(
                job.job_task_list[0].task_work_path, first_outlog
            )
        program_id = self.context.remote_profile.get("program_id")
        program_id = self.context.remote_profile.get("project_id", program_id)
        if program_id is None:
            warnings.warn("program_id is compulsory.")
        job_id, group_id = self.api.job_create(
            job_type=input_data["job_type"],
            oss_path=input_data["job_resources"],
            input_data=input_data,
            program_id=program_id,
            group_id=self.group_id,
        )
        if self.grouped:
            self.group_id = group_id
        job.job_id = str(job_id) + ":job_group_id:" + str(group_id)
        job_id = job.job_id
        job.job_state = JobStatus.waiting
        return job_id

    def _get_job_detail(
        self, job_id: str | int, group_id: int | None
    ) -> dict[str, Any]:
        check_return = self.api.get_job_detail(job_id)
        assert check_return is not None, (
            f"Failed to retrieve tasks information. To resubmit this job, please "
            f"try again, if this problem still exists please delete the submission "
            f"file and try again.\nYou can check submission.submission_hash in the "
            f'previous log or type `grep -rl "{job_id}:job_group_id:{group_id}" '
            f"~/.dpdispatcher/dp_cloud_server/` to find corresponding file. "
            f"You can try with command:\n    "
            f'rm $(grep -rl "{job_id}:job_group_id:{group_id}" ~/.dpdispatcher/dp_cloud_server/)'
        )
        return check_return

    def check_status(self, job: "Job") -> JobStatus:
        if job.job_id == "":
            return JobStatus.unsubmitted
        job_id = job.job_id
        group_id = None
        if isinstance(job.job_id, str) and ":job_group_id:" in job.job_id:
            group_id = None
            ids = job.job_id.split(":job_group_id:")
            job_id, group_id = int(ids[0]), int(ids[1])
            if (
                self.input_data.get("grouped")
                and ":job_group_id:" not in self.input_data
            ):
                self.group_id = group_id
            self.api_version = 2
        dlog.debug(
            f"debug: check_status; job.job_id:{job_id}; job.job_hash:{job.job_hash}"
        )
        check_return = self._get_job_detail(job_id, group_id)
        try:
            dp_job_status = check_return["status"]
        except IndexError as e:
            dlog.error(
                f"cannot find job information in bohrium for job {job.job_id}. check_return:{check_return}; retry one more time after 60 seconds"
            )
            time.sleep(60)
            retry_return = self._get_job_detail(job_id, group_id)
            try:
                dp_job_status = retry_return["status"]
            except IndexError as e:
                raise RuntimeError(
                    f"cannot find job information in bohrium for job {job.job_id} {check_return} {retry_return}"
                )

        job_state = self.map_dp_job_state(
            dp_job_status, check_return.get("exitCode", 0), self.ignore_exit_code
        )
        if job_state == JobStatus.finished:
            job_log = self.api.get_log(job_id)
            if self.input_data.get("output_log"):
                print(job_log, end="")
            self._download_job(job)
        elif self.input_data.get("output_log") and job_state == JobStatus.running:
            job_log = self.api.get_log(job_id)
            print(job_log, end="")
        return job_state

    def _download_job(self, job: "Job") -> None:
        job_url = self.api.get_job_result_url(job.job_id)
        if not job_url:
            return
        job_hash = job.job_hash
        result_filename = job_hash + "_back.zip"
        target_result_zip = os.path.join(self.context.local_root, result_filename)
        self.api.download_from_url(job_url, target_result_zip)
        zip_file.unzip_file(target_result_zip, out_dir=self.context.local_root)
        try:
            os.makedirs(os.path.join(self.context.local_root, "backup"), exist_ok=True)
            shutil.move(
                target_result_zip,
                os.path.join(
                    self.context.local_root,
                    "backup",
                    os.path.split(target_result_zip)[1],
                ),
            )
        except (OSError, shutil.Error) as e:
            dlog.exception("unable to backup file, " + str(e))

    def get_job_error(self, job: "Job") -> str | None:
        """Retrieve diagnostics from the cloud result or job log."""
        try:
            self._download_job(job)
        except Exception as e:
            dlog.debug(f"Could not download result archive for job {job.job_hash}: {e}")
        error_path = os.path.join(
            self.context.local_root, job.job_hash + "_last_err_file"
        )
        if os.path.isfile(error_path):
            with open(error_path) as fp:
                return fp.read()
        job_id = job.job_id
        if isinstance(job_id, str) and ":job_group_id:" in job_id:
            job_id = int(job_id.split(":job_group_id:", 1)[0])
        try:
            return self.api.get_log(job_id)
        except Exception as e:
            dlog.debug(f"Could not retrieve cloud log for job {job.job_hash}: {e}")
            return None

    def check_finish_tag(self, job: "Job") -> bool:
        job_tag_finished = job.job_hash + "_job_tag_finished"
        dlog.info("check if job finished: %s %s", job.job_id, job_tag_finished)
        return self.context.check_file_exists(job_tag_finished)
        # return
        # pass

    def check_if_recover(self, submission: "Submission") -> bool:
        return False
        # pass

    @staticmethod
    def map_dp_job_state(
        status: int | JobStatus,
        exit_code: int,
        ignore_exit_code: bool = True,
    ) -> JobStatus:
        if isinstance(status, JobStatus):
            return status
        map_dict = {
            -1: JobStatus.terminated,
            0: JobStatus.waiting,
            1: JobStatus.running,
            2: JobStatus.finished,
            3: JobStatus.waiting,
            4: JobStatus.running,
            5: JobStatus.terminated,
            6: JobStatus.running,
            9: JobStatus.waiting,
        }
        if status not in map_dict:
            dlog.error(f"unknown job status {status}")
            return JobStatus.unknown
        if status == -1 and exit_code != 0 and ignore_exit_code:
            return JobStatus.finished
        return map_dict[status]

    def kill(self, job: "Job") -> None:
        """Kill the job.

        Parameters
        ----------
        job : Job
            job
        """
        job_id = job.job_id
        self.api.kill(job_id)

    def get_exit_code(self, job: "Job") -> int:
        job_id = self._parse_job_id(job.job_id)
        if job_id <= 0:
            raise RuntimeError(f"cannot parse job id {job.job_id}")

        check_return = self._get_job_detail(job_id, self.group_id)
        return check_return.get("exitCode", -999)

    def _parse_job_id(self, str_job_id: str | int) -> int:
        str_job_id = str(str_job_id)
        job_id = 0
        if "job_group_id" in str_job_id:
            ids = str_job_id.split(":job_group_id:")
            job_id, _ = int(ids[0]), int(ids[1])
        return job_id


DpCloudServer = Bohrium
Lebesgue = Bohrium
