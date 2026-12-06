// E3_MTP_LIFECYCLE_V1: finite, opt-in USB transitions; no host enumeration dependency.
#if defined(TW_HAS_MTP) && !defined(TW_HAS_LEGACY_MTP)
namespace e3_usb {
using Clock = std::chrono::steady_clock;
static std::mutex operation_mutex;
static constexpr int kTransitionMs = 5000;
static constexpr int kChildStopMs = 2000;
static constexpr const char* kGadget = "/config/usb_gadget/g1/";

static std::string Get(const char* name) {
	return android::base::GetProperty(name, "");
}

static bool Enabled() {
	return Get("sys.usb.e3.lifecycle") == "1" && Get("sys.usb.configfs") == "1";
}

static bool Set(const char* name, const std::string& value) {
	if (property_set(name, value.c_str()) == 0)
		return true;
	LOGERR("E3 USB: property_set %s=%s failed\n", name, value.c_str());
	return false;
}

static bool Rescuing() {
	return Get("sys.usb.e3.rescue") == "1";
}

class Transition {
	bool marked;
public:
	Transition() : marked(Set("sys.usb.e3.transition", "busy")) {}
	~Transition() {
		if (marked)
			Set("sys.usb.e3.transition", "idle");
	}
	bool Active() const { return marked && !Rescuing(); }
};

template<typename Predicate>
static bool Wait(Predicate ready, int timeout_ms = kTransitionMs) {
	const auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms);
	do {
		if (Rescuing())
			return false;
		if (ready())
			return true;
		usleep(20000);
	} while (Clock::now() < deadline);
	return !Rescuing() && ready();
}

static bool MissingLink(const char* name) {
	struct stat st;
	const std::string path = std::string(kGadget) + "configs/b.1/" + name;
	return lstat(path.c_str(), &st) == -1 && errno == ENOENT;
}

static bool HasLink(const char* name, const char* function) {
	const std::string path = std::string(kGadget) + "configs/b.1/" + name;
	const std::string expected = std::string(kGadget) + "functions/" + function;
	struct stat st;
	if (lstat(path.c_str(), &st) != 0 || !S_ISLNK(st.st_mode))
		return false;
	// configfs emits relative targets; compare existing canonical objects, not text.
	char* actual_target = realpath(path.c_str(), nullptr);
	char* expected_target = realpath(expected.c_str(), nullptr);
	const bool matches = actual_target && expected_target &&
		strcmp(actual_target, expected_target) == 0;
	free(actual_target);
	free(expected_target);
	return matches;
}

static bool ReadUdc(std::string* udc) {
	if (!android::base::ReadFileToString(std::string(kGadget) + "UDC", udc))
		return false;
	*udc = android::base::Trim(*udc);
	return true;
}

static bool ServiceStopped(const char* name) {
	const std::string state = Get(name);
	return state.empty() || state == "stopped";
}

static bool NoneComplete() {
	std::string udc;
	return Get("sys.usb.config") == "none" && Get("sys.usb.state") == "none" &&
		Get("sys.usb.ffs.ready") == "0" &&
		ServiceStopped("init.svc.adbd") && ServiceStopped("init.svc.fastbootd") &&
		ReadUdc(&udc) && (udc.empty() || udc == "none") &&
		MissingLink("f1") && MissingLink("f2");
}

static bool RequestNone() {
	if (Rescuing())
		return false;
	// Never overwrite the generation of an outstanding init action after a timeout.
	if (Get("sys.usb.e3.teardown_req") == "1") {
		if (Rescuing() || !Set("sys.usb.config", "none") ||
			!Wait([] { return Get("sys.usb.e3.teardown_req") == "0"; })) {
			LOGERR("E3 USB: previous teardown request is still pending\n");
			return false;
		}
	}
	if (Rescuing())
		return false;
	static unsigned int sequence = 0;
	const auto stamp = std::chrono::duration_cast<std::chrono::nanoseconds>(
		Clock::now().time_since_epoch()).count();
	const std::string generation = std::to_string(getpid()) + "-" +
		std::to_string(stamp) + "-" + std::to_string(++sequence);
	// The none property event is queued before the ACK-only request event.
	if (Rescuing() || !Set("sys.usb.e3.teardown_gen", generation) || Rescuing() ||
		!Set("sys.usb.config", "none") || Rescuing() || !Set("sys.usb.e3.teardown_req", "1"))
		return false;
	const bool done = Wait([&generation] {
		return Get("sys.usb.e3.teardown_ack") == generation &&
			Get("sys.usb.e3.teardown_req") == "0" && NoneComplete();
	});
	if (!done)
		LOGERR("E3 USB: teardown timed out gen=%s ack=%s req=%s\n",
			generation.c_str(), Get("sys.usb.e3.teardown_ack").c_str(),
			Get("sys.usb.e3.teardown_req").c_str());
	return done;
}

static void ClosePipe(int& fd) {
	if (fd >= 0)
		close(fd);
	fd = -1;
}

static bool StopChild(pid_t& pid, int& pipe_fd) {
	ClosePipe(pipe_fd);
	if (pid <= 0)
		return true;
	const pid_t child = pid;
	const auto deadline = Clock::now() + std::chrono::milliseconds(kChildStopMs);
	bool sent = false;
	do {
		int status = 0;
		const pid_t result = waitpid(child, &status, WNOHANG);
		if (result == child || (result < 0 && errno == ECHILD)) {
			pid = 0;
			return true;
		}
		if (result < 0 && errno != EINTR) {
			LOGERR("E3 USB: waitpid(%d) failed errno=%d\n", child, errno);
			return false;
		}
		// A successful WNOHANG=0 proves this is still our child before signaling.
		if (result == 0 && !sent) {
			const int killed = kill(child, SIGKILL);
			const int kill_error = killed < 0 ? errno : 0;
			if (kill_error != 0 && kill_error != ESRCH && kill_error != EINTR) {
				LOGERR("E3 USB: kill(%d) failed errno=%d\n", child, kill_error);
				return false;
			}
			if (kill_error != EINTR)
				sent = true;
		}
		usleep(20000);
	} while (Clock::now() < deadline);
	// Preserve the exact PID on timeout; do not silently lose a live child.
	LOGERR("E3 USB: MTP child %d exit timed out\n", child);
	return false;
}

static bool ChildAlive(pid_t& pid) {
	if (pid <= 0)
		return false;
	int status = 0;
	const pid_t result = waitpid(pid, &status, WNOHANG);
	const int wait_error = result < 0 ? errno : 0;
	if (result == 0 || wait_error == EINTR)
		return true;
	LOGERR("E3 USB: MTP child %d exited or wait failed (result=%d errno=%d)\n",
		pid, result, wait_error);
	if (result == pid || wait_error == ECHILD)
		pid = 0;
	return false;
}

static bool UsbReady(bool mtp) {
	const std::string wanted = mtp ? "mtp,adb" : "adb";
	std::string udc;
	const std::string controller = Get("sys.usb.controller");
	return Get("sys.usb.config") == wanted && Get("sys.usb.state") == wanted &&
		Get("init.svc.adbd") == "running" && Get("sys.usb.ffs.ready") == "1" &&
		!controller.empty() && ReadUdc(&udc) && udc == controller &&
		HasLink("f1", "ffs.adb") &&
		(mtp ? Get("sys.usb.ffs.mtp.ready") == "1" && HasLink("f2", "ffs.mtp") : MissingLink("f2"));
}

static bool StopToNone(pid_t& pid, int& pipe_fd) {
	const bool detached = RequestNone();
	const bool stopped = StopChild(pid, pipe_fd);
	// Reset after reaping, so a late descriptor write by the old child cannot win.
	const bool reset = stopped && Set("sys.usb.ffs.mtp.ready", "0");
	return detached && stopped && reset;
}

static bool RestoreAdb(pid_t& pid, int& pipe_fd) {
	if (Rescuing())
		return false;
	const bool detached = RequestNone();
	const bool stopped = StopChild(pid, pipe_fd);
	if (stopped)
		Set("sys.usb.ffs.mtp.ready", "0");
	// No adb start while a none/ACK action can still be pending in init.
	if (!detached || Rescuing() || !Set("sys.usb.config", "adb"))
		return false;
	const bool ready = Wait([] { return UsbReady(false); });
	LOGINFO("E3 USB: adb-only recovery %s; child stopped=%d\n", ready ? "ready" : "timed out", stopped);
	return ready && stopped;
}
} // namespace e3_usb
#endif

