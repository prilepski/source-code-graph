import svc from "./svc";
const serversTabActions = {
    loadServers() {
        return (dispatch) => {
            dispatch({
            });
            svc
                .then((response) => {
                    dispatch({
                        payload: {
                        },
                    });
                })
                .catch(() => {
                    dispatch({
                        payload: {
                        },
                    });
                });
        };
    },
    deleteServer(serverId) {
        return (dispatch) => {
            svc
                .then(() => {
                })
                .catch((err) => {
                    dispatch({
                        payload: {
                        },
                    });
                });
        };
    },
    deleteNonActiveServers() {
        return (dispatch) => {
            svc
                .then(() => {
                })
                .catch(() => {
                    dispatch({
                        payload: {
                        },
                    });
                });
        };
    },
};
export default serversTabActions;
