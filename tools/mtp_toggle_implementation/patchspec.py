"""Exact candidate transformations; all bases are verified as complete pinned blobs."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
PATCH_ID = "E3_MTP_LIFECYCLE_V1"
EP0_ID = "E3_MTP_KEEP_EP0_V1"
EP0_HUNKS = {
    "mtp/ffs/MtpFfsHandle.cpp": (
        ("MtpFfsHandle::MtpFfsHandle(int controlFd) {\n", "MtpFfsHandle::MtpFfsHandle(int controlFd) : mCtx(0) {\n"),
        ("""void MtpFfsHandle::close() {
\tio_destroy(mCtx);
\tcloseEndpoints();
\tcloseConfig();
}
""", """void MtpFfsHandle::close() {
\t// E3_MTP_KEEP_EP0_V1: retry data endpoints without unregistering the gadget.
\tif (mCtx != 0) {
\t\tio_destroy(mCtx);
\t\tmCtx = 0;
\t}
\tcloseEndpoints();
\tmEventFd.reset();
\t// mControl owns ep0; unique_fd releases it when the handle is destroyed.
}
"""),
    ),
    "mtp/ffs/MtpServer.cpp": (("""void MtpServer::run() {
\tif (mHandle->start(mPtp)) {
\t\tMTPE("Failed to start usb driver!\\n");
\t\tmHandle->close();
        int controlFd = open(FFS_MTP_EP0, O_RDWR);
        bool ffs_ok = access(FFS_MTP_EP0, W_OK) == 0;
        if (ffs_ok) {
            bool aio_compat = android::base::GetBoolProperty("sys.usb.ffs.aio_compat", false);
            mHandle = aio_compat ? new MtpFfsCompatHandle(controlFd) : new MtpFfsHandle(controlFd);
            mHandle->writeDescriptors(mPtp);
        } else {
            mHandle = new MtpDevHandle(controlFd);
        }
\t\treturn;
\t}
""", """void MtpServer::run() {
\tif (mHandle->start(mPtp)) {
\t\tMTPE("Failed to start usb driver!\\n");
\t\tmHandle->close();
\t\t// E3_MTP_KEEP_EP0_V1: the outer loop retries this same handle.
\t\treturn;
\t}
"""),),
}

NONE_OLD = """on property:sys.usb.config=none && property:sys.usb.configfs=1
    write /config/usb_gadget/g1/UDC "none"
    stop adbd
    stop fastbootd
    setprop sys.usb.ffs.ready 0
    rm /config/usb_gadget/g1/configs/b.1/f1
    setprop sys.usb.state ${sys.usb.config}
"""
NONE_NEW = """# E3_MTP_LIFECYCLE_V1: one teardown action also preserves direct-none callers.
on property:sys.usb.config=none && property:sys.usb.configfs=1
    write /config/usb_gadget/g1/UDC "none"
    stop adbd
    stop fastbootd
    setprop sys.usb.ffs.ready 0
    setprop sys.usb.ffs.mtp.ready 0
    rm /config/usb_gadget/g1/configs/b.1/f1
    rm /config/usb_gadget/g1/configs/b.1/f2
    setprop sys.usb.state none

# C++ queues none first, then req=1; this action only acknowledges that barrier.
# req=0 is last: an outstanding generation must never be overwritten on timeout.
on property:sys.usb.e3.teardown_req=1 && property:sys.usb.configfs=1 && property:sys.usb.e3.lifecycle=1
    setprop sys.usb.e3.teardown_ack ${sys.usb.e3.teardown_gen}
    setprop sys.usb.e3.teardown_req 0
"""

E3_CHECK = """static bool E3MtpLifecycleEnabled() {
\treturn android::base::GetBoolProperty("sys.usb.e3.lifecycle", false) &&
\t\tandroid::base::GetBoolProperty("sys.usb.configfs", false);
}

"""

def snippet(name):
    return (HERE / "snippets" / name).read_text(encoding="utf-8")

def toggle_hunks(relative):
    if relative == "etc/init.rc":
        return ((NONE_OLD, NONE_NEW),)
    if relative == "partitionmanager.cpp":
        start = "bool TWPartitionManager::Enable_MTP(void) {\n"
        stop = "bool TWPartitionManager::Disable_MTP(void) {\n"
        return (
            ("#include <sys/wait.h>\n", "#include <sys/wait.h>\n#include <chrono>\n#include <mutex>\n"),
            (start, snippet("e3_lifecycle.cpp.inc") + start),
            (start, start + snippet("enable_mtp.cpp.inc")),
            (stop, stop + snippet("disable_mtp.cpp.inc")),
        )
    if relative == "mtp/ffs/MtpServer.cpp":
        return (
            ("static const int SN_EVENT_LOG_ID", "// E3_MTP_LIFECYCLE_V1: child-to-parent driver startup status.\n" + E3_CHECK + "static const int SN_EVENT_LOG_ID"),
            ("\t\tmHandle->writeDescriptors(mPtp);\n", """\t\tif (!mHandle->writeDescriptors(mPtp) && E3MtpLifecycleEnabled()) {
\t\t\tandroid::base::SetProperty("sys.usb.ffs.mtp.ready", "0");
\t\t\tandroid::base::SetProperty("sys.usb.e3.mtp_start_status", "descriptor_error");
\t\t}
"""),
            ("\t\tMTPE(\"Failed to start usb driver!\\n\");\n", """\t\tMTPE("Failed to start usb driver!\\n");
\t\tif (E3MtpLifecycleEnabled())
\t\t\tandroid::base::SetProperty("sys.usb.e3.mtp_start_status", "start_error");
"""),
            ("\n\twhile (1) {\n\t\tint ret = mRequest.read(mHandle);", """\n\tif (E3MtpLifecycleEnabled())
\t\tandroid::base::SetProperty("sys.usb.e3.mtp_start_status", "started");

\twhile (1) {
\t\tint ret = mRequest.read(mHandle);"""),
        )
    if relative == "mtp/ffs/mtp_MtpServer.cpp":
        return (
            ("#include <cutils/properties.h>\n", "#include <cutils/properties.h>\n#include <android-base/properties.h>\n"),
            ("void twmtp_MtpServer::set_device_info()", "// E3_MTP_LIFECYCLE_V1: report terminal ep0/descriptor startup errors.\n" + E3_CHECK + "void twmtp_MtpServer::set_device_info()"),
            ("\tbool ffs_ok = access(FFS_MTP_EP0, W_OK) == 0;\n", """\tbool ffs_ok = access(FFS_MTP_EP0, W_OK) == 0;
\tif (!ffs_ok && E3MtpLifecycleEnabled()) {
\t\tandroid::base::SetProperty("sys.usb.e3.mtp_start_status", "ep0_error");
\t\treturn;
\t}
"""),
            ("\tif (controlFd < 0) {\n", """\tif (controlFd < 0) {
\t\tif (E3MtpLifecycleEnabled())
\t\t\tandroid::base::SetProperty("sys.usb.e3.mtp_start_status", "ep0_error");
"""),
            ("\trefserver = server;\n", """\tif (E3MtpLifecycleEnabled() &&
\t\tandroid::base::GetProperty("sys.usb.e3.mtp_start_status", "") == "descriptor_error")
\t\treturn; // The fork child exits; the kernel closes every owned endpoint.
\trefserver = server;
"""),
        )
    return ()

TARGETS = ("etc/init.rc", "partitionmanager.cpp", "mtp/ffs/MtpFfsHandle.cpp",
           "mtp/ffs/MtpServer.cpp", "mtp/ffs/mtp_MtpServer.cpp")
